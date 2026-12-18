"""Prepare an explicit read using this task's own product anchors and official window."""
import time
import unicodedata

from app.core import buyin_setup, buyin_setup_store as store
from app.core.research import store as research_store
from app.core.errors import ApiError
from app.core.research.sources import buyin_sku


def _name(value):
    return "".join(unicodedata.normalize("NFKC", value or "").casefold().split())


async def resolve_sku(task_id):
    task = await research_store.read(task_id)
    sku = buyin_sku(task)
    if sku:
        return sku
    # A name-only intake has not chosen an identity yet. Only a unique attached
    # product whose title contains the submitted name may fill that missing link.
    name = _name(task.get("productName"))
    candidates = {}
    rows = [*((task.get("sourceReports") or {}).get("discovery") or {}).get("leads", []),
            *(task.get("discoveryPool") or [])]
    for row in rows:
        for card in row.get("productCards") or []:
            if card.get("source") != "video_anchor" or not name or name not in _name(card.get("title")):
                continue
            candidate = buyin_sku({"productUrl": card.get("url")})
            if candidate and str(card.get("productId") or "") == candidate:
                candidates[candidate] = card["url"]
    if task.get("productUrl") or len(candidates) != 1:
        raise ApiError(409, "尚未确认本商品编号，本期商品卡缺失或不唯一。请在“编辑商品”补充本商品的抖音商品链接后读取。")
    sku, task["productUrl"] = next(iter(candidates.items()))
    from app.core.research.similarity import refresh_product_matches
    await refresh_product_matches(task)
    await research_store.save(task)
    return sku


def request(task_id, actor, run_id, sku):
    folder = store.directory()
    with store.lock(folder):
        state = store.read(folder)
        if (state.get("taskId"), state.get("actor"), state.get("runId"), state.get("sku")) != (task_id, actor, run_id, sku):
            raise ApiError(409, "原窗口或商品已经变化，请刷新当前任务后重试。")
        starting = (state.get("status") == "opening" and not state.get("workerPid")
                    and time.time() - state.get("heartbeat", 0) < 25)
        worker_ok = starting or not state.get("workerPid") or buyin_setup.worker_alive(state)
        if state.get("bridgeMode") != "native" or state.get("status") not in store.LIVE or not worker_ok:
            raise ApiError(409, "请先连接当前已登录的百应窗口。")
        if not (state.get("verifiedPromotionId") or state.get("initialPromotionId")):
            raise ApiError(409, "本商品尚无可核实的推广编号，请在原百应窗口打开本商品详情后核对。")
        if state["status"] != "checking":
            state.update(readRequested=True, message="正在原百应窗口打开本商品并读取结算金额榜。")
            store.save(folder, state)