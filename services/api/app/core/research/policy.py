"""Research rules shared by creation, evidence and the saved-script boundary."""
import unicodedata

CARD_SOURCES = {"video_anchor", "platform_card", "product_card", "authorized_report"}


def settlement_preview_allowed(task):
    if task.get("settlementAnalysis"):
        return True
    buyin = (task.get("sourceReports") or {}).get("buyin") or {}
    receipt = (buyin.get("rankings") or {}).get("settlement") or {}
    snapshot = receipt.get("snapshot") or {}
    rows = task.get("settlement") or []
    snapshot_id = snapshot.get("sourceSnapshotId")
    return bool(snapshot.get("evidenceType") == "official_report_rows"
                and snapshot.get("rankingMetric") == "settlement"
                and snapshot.get("partial") is True and snapshot.get("sourceExhausted") is True
                and snapshot_id and 1 <= len(rows) < 10 and len(rows) == snapshot.get("availableRows")
                and all(row.get("evidenceType") == "official_report_row"
                        and row.get("sourceSnapshotId") == snapshot_id
                        and row.get("settlementRank") == rank for rank, row in enumerate(rows, 1)))


def same_product_name(left, right):
    def normalized(value):
        return "".join(unicodedata.normalize("NFKC", value or "").casefold().split())
    name = normalized(left)
    return bool(name and name == normalized(right))