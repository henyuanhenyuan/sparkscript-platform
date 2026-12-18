"""Add genuine work links only after matching the saved board to the official rows."""
import asyncio
import time
from urllib.parse import parse_qs, urlsplit

from app.core import buyin_native as native, buyin_setup_store as store
from app.core.buyin_official_rows import work_url
from app.core.errors import ApiError
from app.core.research.rankings import analysis_videos
from app.core.research.sources import buyin_sku


def apply_links(task, report):
    rows = analysis_videos(task)
    incoming = report.get("rows") or []
    keys = ("settlementRank", "description", "author", "publishedAt", "settlementAmountText", "salesVolumeText")
    if (len(rows) != len(incoming) or not rows or any(
            any(old.get(key) != new.get(key) for key in keys)
            or old.get("sourceUrl") != report.get("reportUrl") for old, new in zip(rows, incoming))):
        raise ApiError(409, "百应原窗口榜单与已保存的排名不同，请先回到第 2 步读取最新榜单后重试。")
    links = [work_url(row.get("url")) for row in incoming]
    known = [link for link in links if link]
    if len(known) != len(set(known)) or any(old.get("url") and link and old["url"] != link for old, link in zip(rows, links)):
        raise ApiError(409, "作品链接与原榜记录冲突，已停止补链。")
    resolved = 0
    for row, link in zip(rows, links):
        if link:
            resolved += not bool(row.get("url"))
            if not row.get("url") and (row.get("speech") or {}).get("status") == "error":
                row["speech"] = {"status":"pending","slices":[],"message":"作品链接已核实，等待提取口播。"}
            row.update(url=link, linkStatus="verified", linkEvidence={
                "sourceUrl": report["reportUrl"], "observedAt": report["observedAt"], "method": "official_row_open"})
    return resolved


async def _ready_window(task_id, sku, timeout=60):
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = await asyncio.to_thread(store.get, store.directory() / "setup.json")
        if (last.get("taskId") == task_id and last.get("sku") == sku and last.get("bridgeMode") == "native"
                and last.get("status") in {"waiting", "ready"} and last.get("loginVerified")
                and not last.get("openPromotionId") and not last.get("readRequested")):
            return last
        if last.get("status") == "error" or last.get("nativeFailure"):
            raise ApiError(409, last.get("nativeFailure") or last.get("message") or "连接本商品的百应原窗口失败。")
        await asyncio.sleep(.4)
    message = str((last or {}).get("message") or "")
    raise ApiError(409, (message + " " if message else "") + "连接本商品的百应原窗口超时，请保持窗口打开后重试。")


async def resolve(task, actor_id, progress=None):
    rows = analysis_videos(task)
    missing = [row for row in rows if row.get("evidenceType") == "official_report_row" and not row.get("url")]
    if not missing or not actor_id or not (sku := buyin_sku(task)):
        return 0
    from app.core.buyin_product_entry import find_promotion, promotion_page
    sources = {row.get("sourceUrl") for row in rows if row.get("evidenceType") == "official_report_row"}
    promotion = None
    if len(sources) == 1 and (source := next(iter(sources))):
        candidates = parse_qs(urlsplit(source).query).get("id", [])
        if len(candidates) == 1 and promotion_page(candidates[0]) == source:
            promotion = candidates[0]
    if not promotion:
        promotion = await find_promotion(task["id"], sku, resolve=False)
    if not promotion:
        raise ApiError(409, "本商品的百应推广入口尚未核实，请先回到第 2 步核对榜单。")
    from app.core import buyin_lease, buyin_setup
    async with buyin_lease.lease():
        state = await asyncio.to_thread(store.get, store.directory() / "setup.json")
        worker_ok = not state.get("workerPid") or buyin_setup.worker_alive(state)
        matching = (state.get("actor") == actor_id and state.get("taskId") == task["id"]
                    and state.get("sku") == sku and state.get("bridgeMode") == "native"
                    and state.get("status") in {"waiting", "ready"} and worker_ok)
        if not matching or not state.get("loginVerified"):
            # The analysis stage must be able to move the same native window to this
            # task instead of asking the user to reconnect before every product.
            try:
                await asyncio.to_thread(buyin_setup.operation, "start", task["id"], actor_id,
                                        sku=sku, promotion_id=promotion)
            except ApiError as exc:
                raise ApiError(409, "自动连接本商品的百应原窗口失败：" + exc.message) from exc
        state = await _ready_window(task["id"], sku)
        if progress:
            await progress("speech.links.start", {"total": len(missing)})
        result = await asyncio.to_thread(native.invoke, "work-links", state["nativeWindow"],
                                         sku=sku, promotion_id=promotion)
        report = native.snapshot(result["report"], sku, promotion)
        count = apply_links(task, report)
    if progress:
        await progress("speech.links", {"completed": count, "total": len(missing)})
    return count