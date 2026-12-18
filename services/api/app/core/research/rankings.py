"""Independent Buyin ranking metrics, original official amounts and analysis provenance."""
import re
import unicodedata
from datetime import date
from decimal import Decimal

from app.core.errors import ApiError
from app.core.research.gmv import UNITS, amount, metric_header

METRICS = {"gmv", "settlement"}


def official_empty_gmv(report):
    coverage = report.get("rankingCoverage") or {}
    return (not report.get("rows") and report.get("rankingMetric") != "settlement" and
            coverage.get("scope") == "official" and coverage.get("totalVideos") == 0 and
            coverage.get("periodStart") and coverage.get("periodEnd") and
            coverage["periodStart"] <= coverage["periodEnd"])


def scoped_gmv_ranking(rows, coverage):
    """Return source ranks or a calculation over one product and one reporting period."""
    periods = {(r["periodStart"], r["periodEnd"]) if r.get("periodStart") and r.get("periodEnd")
               else (r.get("periodLabel"), r.get("observedOn")) for r in rows}
    metrics = {metric_header(r["gmvMetric"]).group() for r in rows}
    if len(periods) != 1 or len(metrics) != 1:
        raise ApiError(400, "GMV 记录须来自同一统计周期、同一成交指标。")
    ranked = [row for row in rows if row.get("sourceRank")]
    if ranked and len(ranked) != len(rows):
        raise ApiError(400, "同一报告不能混合来源排名和未排名记录。")
    total = (coverage or {}).get("totalVideos")
    declared = (coverage or {}).get("scope")
    if ranked:
        ranked.sort(key=lambda row: row["sourceRank"])
        ranks = [row["sourceRank"] for row in ranked]
        if len(set(ranks)) != len(ranks):
            raise ApiError(400, "来源排名重复，请核对同一统计期的百应报告。")
        known = [row["gmvCents"] for row in ranked if "gmvCents" in row]
        if any(left < right for left, right in zip(known, known[1:])):
            raise ApiError(400, "百应来源排名和可见成交金额的降序不一致。")
        top = [row for row in ranked if row["sourceRank"] <= 10]
        complete = ranks[:10] == list(range(1, 11)) or (
            declared == "official" and total == len(rows) and ranks == list(range(1, total + 1)))
        scope = "official" if complete else "partial"
        for row in top:
            row["gmvRank"] = row["sourceRank"]
    else:
        if any("gmvCents" not in row for row in rows):
            raise ApiError(400, "没有来源排名时，计算 GMV 顺序需要每条视频的精确成交金额。")
        top = sorted(rows, key=lambda row: (-row["gmvCents"], row["id"]))[:10]
        scope = "complete_details" if declared == "complete_details" and total == len(rows) else "partial"
        if scope == "complete_details":
            for rank, row in enumerate(top, 1):
                row["gmvRank"] = rank
    if not top:
        raise ApiError(400, "当前报告没有提供来源排名前十的作品。")
    first = rows[0]
    return top, {"scope": scope, "observedVideos": len(rows), "shownVideos": len(top),
                 **{key: first[key] for key in ("periodStart", "periodEnd", "periodLabel", "observedOn") if first.get(key)},
                 **({"totalVideos": total} if total is not None else {})}


def mark_received(task, receipt, observed_at, snapshot=None):
    metric=task["lastImport"]["rankingMetric"]
    count=len(task.get("settlement" if metric=="settlement" else "buyin",[]))
    partial=bool(snapshot and snapshot.get("partial") is True and snapshot.get("sourceExhausted") is True
                 and snapshot.get("evidenceType")=="official_report_rows" and snapshot.get("availableRows")==count and 1<=count<10)
    if count != 10 and not partial:
        return
    if "rankings" not in receipt:
        legacy={k:receipt[k] for k in ("acceptedAt","snapshot","lastSnapshotId") if k in receipt}
        receipt["rankings"]={"gmv":legacy} if legacy else {}
    item=receipt["rankings"].setdefault(metric,{})
    item.update(acceptedAt=snapshot["observedAt"] if snapshot else observed_at,sourceUrl=task["lastImport"]["sourceUrl"])
    item.pop("snapshot",None)
    if snapshot:
        item.update(snapshot=snapshot,lastSnapshotId=snapshot["id"])
    for key in ("acceptedAt","snapshot","lastSnapshotId"):
        receipt.pop(key,None)
        if key in item:
            receipt[key]=item[key]


def analysis_basis(task):
    if task.get("settlementAnalysis"):
        return "settlement"
    preferred = task.get("analysisBasis") or ("gmv" if task.get("points") else None)
    if preferred in METRICS and len(task.get("buyin" if preferred == "gmv" else "settlement") or []) == 10:
        return preferred
    if len(task.get("settlement") or []) == 10:
        return "settlement"
    return "settlement" if len(task.get("settlement") or [])>len(task.get("buyin") or []) else "gmv"


def analysis_videos(task):
    if adopted := task.get("settlementAnalysis"):
        return adopted.get("videos", task.get("analysisVideos") or [])
    return task.get("settlement" if analysis_basis(task) == "settlement" else "buyin") or []


def evidence_signature(task):
    return (analysis_basis(task), [(r["id"],r.get("transcript"),r.get("sourceUrl"),
                                   r.get("productUrl")) for r in analysis_videos(task)])


def batch_metric(batch):
    declared = batch.get("rankingMetric")
    kinds = [row.get("rankingMetric") or ("settlement" if "settlementRank" in row or "settlementAmountText" in row
                                          else declared or "gmv") for row in batch.get("rows",[])]
    if declared:
        kinds.append(declared)
    if not kinds:
        return "gmv"
    if any(not isinstance(kind,str) or kind not in METRICS or kind != kinds[0] for kind in kinds):
        raise ApiError(400,"每份百应榜单须使用同一排序指标，GMV 与结算榜请分别提交。")
    return kinds[0]


def _raw_text(value):
    return re.sub(r"\s+","",unicodedata.normalize("NFKC",value)).replace("￥","¥")


def money_bounds(original, unit=None):
    """Return bounds for contradiction checks. Only an exact source cell becomes an amount."""
    raw=_raw_text(original).replace("W","万").replace("w","万").replace("K","千").replace("k","千")
    if unit is not None and unit not in UNITS:
        raise ValueError("结算金额单位不明确")
    token=r"[¥]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:亿元|万元|千元|元|亿|万|千|分)?"
    pair=re.fullmatch(f"({token})[-~～—–至到]({token})",raw)
    def value(s, fallback=None):
        m=re.fullmatch(r"¥?([\d,.]+)(亿元|万元|千元|元|亿|万|千|分)?",s)
        if not m:
            raise ValueError("结算金额或档位无法核对")
        label=m[2] or fallback or unit or "元"
        label={"亿":"亿元","万":"万元","千":"千元"}.get(label,label)
        val=Decimal(m[1].replace(",",""))*({"千元":Decimal(1000)}|UNITS)[label]
        if val>=10**15 or val*100!=(val*100).to_integral_value():
            raise ValueError("结算金额超出范围或无法精确到分")
        return val
    if pair:
        # A scalar without a unit inside a displayed band is not published as an exact monetary value.
        hi_match=re.fullmatch(r"¥?([\d,.]+)(亿元|万元|千元|元|亿|万|千|分)?",pair[2])
        lo_match=re.fullmatch(r"¥?([\d,.]+)(亿元|万元|千元|元|亿|万|千|分)?",pair[1])
        hi=value(pair[2])
        if lo_match and not lo_match[2] and hi_match and hi_match[2]:
            try:
                lo_scaled=value(pair[1],hi_match[2])
            except ValueError:
                lo_scaled=None
            lo=lo_scaled if lo_scaled is not None and lo_scaled<=hi else value(pair[1])
        else:
            lo=value(pair[1])
        if lo>hi:
            raise ValueError("结算金额档位的起止倒置")
        return lo,hi,False
    bound=re.fullmatch(f"([<>≤≥]?)({token})(以上|以下|以内|\\+)?",raw)
    if not bound or bound[1] and bound[3]:
        raise ValueError("需要官方显示的结算金额或明确的金额档位")
    n=value(bound[2])
    if bound[1] in ("<","≤") or bound[3] in ("以下","以内"):
        return Decimal(0),n,False
    if bound[1] in (">","≥") or bound[3] in ("以上","+"):
        return n,None,False
    return n,n,True


def settlement_row(row, observed_on):
    if not row.get("settlementRank") or not row.get("settlementAmountText"):
        raise ValueError("结算榜需要每条作品的官方排名和原始结算金额或档位")
    if row.get("settlementSortEvidence","source_rank") not in ("source_rank","descending_column"):
        raise ValueError("结算排序须由官方名次或结算金额降序控件证明")
    capture_day=observed_on
    if row.get("observedOn"):
        capture_day=date.fromisoformat(row["observedOn"])
        if (observed_on-capture_day).days not in (0,1):
            raise ValueError("结算榜观察日与本次官方采集或文件导入的观察时间不符")
    if row.get("periodStart") or row.get("periodEnd"):
        if not row.get("periodStart") or not row.get("periodEnd"):
            raise ValueError("结算榜的绝对期间需要同时提供开始与结束日期")
        first,last = (date.fromisoformat(row[k]) for k in ("periodStart","periodEnd"))
        if (last-first).days != 29 or (capture_day-last).days not in (0,1):
            raise ValueError("结算榜须为含首尾的近30天，截止日为观察当天或前一天")
    elif row.get("periodLabel")!="近30天" or not row.get("observedOn"):
        raise ValueError("需要该官方榜单的近30天筛选及实际观察日，或明确起止日期")
    lower,_,exact=money_bounds(row["settlementAmountText"],row.get("settlementUnit"))
    row.update(rankingMetric="settlement",settlementSortEvidence=row.get("settlementSortEvidence","source_rank"))
    if exact:
        row["settlementAmount"]=format(lower,".2f")
    if "gmv" in row:
        header=metric_header(row.get("gmvMetric",""))
        if not header:
            raise ValueError("另列的精确 GMV 须注明官方成交金额、支付金额或 GMV 列名")
        if "sourceAmount" not in row:
            raise ValueError("另列的精确 GMV 需要保留对应单元格中的原始金额与单位")
        unit=row.get("sourceUnit") or header[1]
        if unit and (unit not in UNITS or header[1] and unit!=header[1]):
            raise ValueError("另列的精确 GMV 单位与来源指标不符")
        normalized,stated=amount(row["sourceAmount"],unit)
        if not stated:
            raise ValueError("另列的精确 GMV 需要官方列或单元格明确金额单位")
        if Decimal(normalized)!=Decimal(row["gmv"]):
            raise ValueError("额外的 GMV 与原始成交金额不一致")
        row.update(sourceUnit=stated,gmvCents=int(Decimal(row["gmv"])*100),gmv=float(Decimal(row["gmv"])),
                   gmvSourceUrl=row.get("gmvSourceUrl",row["sourceUrl"]))
    if row.get("salesVolumeText"):
        row["salesSourceUrl"]=row.get("salesSourceUrl",row["sourceUrl"])
        raw=_raw_text(row["salesVolumeText"])
        exact_units=re.fullmatch(r"(\d{1,3}(?:,\d{3})+|\d+)(?:件)?",raw)
        if exact_units:
            row["salesVolume"]=int(exact_units[1].replace(",",""))
    row.pop("sourceRank",None)
    return row


def merge_settlement(previous, indexed):
    incoming=[r for r in indexed.values() if r["settlementRank"] <= 10]
    if not incoming:
        raise ApiError(400,"没有取得官方结算前十的作品。")
    selected={r["id"]:r for r in previous} if len(incoming)<10 else {}
    for row in incoming:
        old=selected.get(row["id"])
        if old and len(incoming)<10 and (old["settlementRank"],old["settlementAmountText"]) != (row["settlementRank"],row["settlementAmountText"]):
            raise ApiError(409,"已有结算名次或金额与本次部分报告不一致，请提交完整同一期前十。")
        if old:
            merged = dict(row)
            for field in ("speech", "speechQuality", "transcript", "transcriptBy", "transcriptAt", "linkEvidence"):
                if not merged.get(field) and old.get(field):
                    merged[field] = old[field]
            row = merged
        selected[row["id"]]=row
    rows=sorted(selected.values(),key=lambda r:r["settlementRank"])
    compare=([*previous,*incoming] if len(incoming)<10 else incoming)
    if len({(r.get("periodStart"),r.get("periodEnd"),r.get("periodLabel"),r.get("observedOn"),r["sourceUrl"]) for r in compare})!=1:
        raise ApiError(409,"不能拼接不同统计期间或来源的结算榜。请提交完整同一期前十。")
    if len({r["sourceSnapshotId"] for r in compare if r.get("sourceSnapshotId")})>1:
        raise ApiError(409,"同一结算榜不能混用多个官方快照。")
    if not incoming[0].get("periodStart") and len(incoming)<10:
        tags={row.get("sourceSnapshotId") for row in compare}
        if len(tags)!=1 or None in tags:
            raise ApiError(409,"仅标注近30天的榜单请一次导入同次观察的十条；分批导入需要同一个官方快照标识。")
    if len({r["settlementRank"] for r in rows})!=len(rows):
        raise ApiError(400,"同一结算名次对应多条作品，请核对官方榜单。")
    ceiling=None
    for r in rows:
        low,high,_=money_bounds(r["settlementAmountText"],r.get("settlementUnit"))
        if ceiling is not None and low>ceiling:
            raise ApiError(400,"结算金额或档位与官方降序名次矛盾。")
        if high is not None:
            ceiling=high if ceiling is None else min(high,ceiling)
    return rows