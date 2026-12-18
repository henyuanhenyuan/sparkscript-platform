"""Resolve the official promotion-detail entry from verified anchors on this product's videos."""
import re
from datetime import datetime, timedelta
from itertools import islice
from urllib.parse import parse_qs, urlsplit

from app.core import buyin_setup_store as store
from app.core.errors import ApiError

PROMOTION_PAGE = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting"


def promotion_page(identifier):
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9]{1,32}", identifier):
        return None
    return PROMOTION_PAGE + "?id=" + identifier


def observed_promotion(sku, candidates):
    """Cross-check candidate entry IDs against private same-day official SKU observations."""
    from app.core.buyin_official_rows import CHINA, KIND
    now = datetime.now(CHINA)
    observed = set()
    for pointer in islice((store.directory() / "snapshots").glob("*/current-settlement.json"), 512):
        metadata = store.get(pointer)
        if (metadata.get("productId") != sku or metadata.get("evidenceType") != KIND
                or metadata.get("observedOn") != now.date().isoformat()
                or not re.fullmatch(r"[a-f0-9]{32}", str(metadata.get("id", "")))):
            continue
        try:
            captured_at = datetime.fromisoformat(metadata["capturedAt"])
            if captured_at.tzinfo is None or captured_at > now + timedelta(minutes=2):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        report = store.get(pointer.parent / (metadata["id"] + ".json"))
        rows = report.get("rows") or []
        if (not 1 <= len(rows) <= 10 or not metadata.get("sourceSnapshotId")
                or any(row.get("sourceSnapshotId") != metadata["sourceSnapshotId"]
                       or row.get("evidenceType") != "official_report_row"
                       or row.get("sourceUrl") != report.get("sourceUrl") for row in rows)):
            continue
        observed.update(code for code in candidates if report.get("sourceUrl") == promotion_page(code))
    return next(iter(observed)) if len(observed) == 1 else None


def captured_promotion_ids(sku, rows):
    """Promotion entries already recorded on this task's official captured rows."""
    from app.core.research.sources import buyin_sku
    ids = set()
    for row in rows:
        source = str(row.get("sourceUrl") or "")
        parts = urlsplit(source)
        candidates = parse_qs(parts.query).get("id", [])
        row_sku = buyin_sku({"productUrl": row.get("productUrl") or ""})
        if (parts.scheme == "https" and parts.hostname == "buyin.jinritemai.com"
                and parts.path == "/dashboard/merch-picking-library/merch-promoting"
                and len(candidates) == 1 and (not row_sku or row_sku == sku)):
            ids.add(candidates[0])
    return ids


def promotion_ids(sku, anchors, rows):
    """Captured official rows outrank discovery anchors when they disagree."""
    from app.core.research.sources import buyin_sku
    anchor_ids = {code for code, url in anchors if buyin_sku({"productUrl": url}) == sku}
    return captured_promotion_ids(sku, rows) or anchor_ids


async def find_promotion(task_id, sku, *, resolve=False):
    if not sku:
        return None
    from sqlalchemy import text
    from app.core.db import session_factory
    from app.core.research.sources import buyin_sku
    async with session_factory() as session:
        payload = (await session.execute(text(
            "SELECT payload FROM product_research WHERE id=:id AND payload->>'deletedAt' IS NULL"
        ), {"id": task_id})).scalar_one_or_none()
    manual = (payload or {}).get("buyinPromotionId")
    if isinstance(manual, str) and re.fullmatch(r"[0-9]{1,32}", manual):
        return manual
    manual_sku = (payload or {}).get("manualSku")
    async with session_factory() as session:
        anchors = (await session.execute(text("""
            SELECT DISTINCT card->>'promotionId',card->>'url'
            FROM product_research t
            CROSS JOIN LATERAL jsonb_array_elements(
                coalesce(t.payload#>'{sourceReports,discovery,leads}','[]'::jsonb)
                || coalesce(t.payload->'discoveryPool','[]'::jsonb)) AS v
            CROSS JOIN LATERAL jsonb_array_elements(coalesce(v->'productCards','[]'::jsonb)) AS card
            WHERE t.id=:id AND t.payload->>'deletedAt' IS NULL
                  AND card->>'source'='video_anchor' AND card->>'productId'=:sku
                  AND card->>'matched'='true' AND card->>'promotionId' ~ '^[0-9]{1,32}$'
            """), {"id": task_id, "sku": sku})).all()
    ids = {code for code, url in anchors if buyin_sku({"productUrl": url}) == sku}
    if len(ids) != 1:
        # Imported or captured settlement rows already carry the official promotion
        # entry. A conflicting discovery anchor must not hide it, or switching back
        # to a completed task loses the board it already verified.
        rows = list((payload or {}).get("settlement") or [])
        rows += list((payload or {}).get("buyin") or [])
        ids = promotion_ids(sku, anchors, rows)
    if ids:
        if len(ids) == 1:
            return next(iter(ids))
        from asyncio import to_thread
        return await to_thread(observed_promotion, sku, ids)
    from asyncio import to_thread
    state = await to_thread(store.get, store.directory() / "setup.json")
    if state.get("taskId") == task_id and state.get("sku") == sku:
        saved = state.get("verifiedPromotionId") or state.get("initialPromotionId")
        if promotion_page(saved):
            return saved
    if not resolve or manual_sku:
        # A task with an operator-confirmed SKU never needs the paid external
        # resolver; the official board is read from the attached browser or an import.
        return None
    # Status polling stays local. Only an explicit start/confirm may look up the
    # original video's attached product when search results omitted that anchor.
    from app.core import buyin_product_resolver
    from app.core.research import store as research_store
    from app.core.integrations import get_connection
    task = await research_store.task_product(task_id)
    if buyin_sku(task) != sku:
        return None
    return await buyin_product_resolver.resolve(task["productUrl"], sku, await get_connection("tikhub"))


def request_promotion(task_id, actor, run_id, sku, identifier):
    if not promotion_page(identifier):
        raise ApiError(409, "本任务还没有可交叉核对的商品推广编号，请在官方选品页查找商品。")
    folder = store.directory()
    with store.lock(folder):
        state = store.read(folder)
        if (state.get("taskId"),state.get("actor"),state.get("runId"),state.get("sku")) != (task_id,actor,run_id,sku):
            raise ApiError(409, "授权窗口或任务商品已变更，请刷新当前任务。")
        if state.get("automaticRead"):
            raise ApiError(409, "当前百应窗口正在自动核对榜单，无需手动打开商品页面。")
        if state.get("status") != "waiting" or not state.get("canOpenProduct"):
            raise ApiError(409, "请将本商品百应详情地址复制到已扫码的官方窗口。")
        state.update(openPromotionId=identifier, verifiedPromotionId=identifier, message="正在原百应窗口打开本商品的推广详情。")
        store.save(folder, state)


def take_promotion(folder, run_id):
    with store.lock(folder):
        state = store.read(folder)
        if state.get("runId") != run_id or state.get("status") != "waiting":
            return None
        identifier = state.pop("openPromotionId", None)
        if identifier:
            store.save(folder, state)
        return promotion_page(identifier)