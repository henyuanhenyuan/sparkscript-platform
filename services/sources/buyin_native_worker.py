"""A hidden controller of an existing browser; never opens or closes user windows."""
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from app.core import buyin_setup_store as store, buyin_native as native
from app.core.errors import ApiError


def run(browser_id, folder):
    with store.lock(folder):
        current = store.read(folder)
        if current.get("browserId") != browser_id or current.get("status") not in store.LIVE | {"ready"}:
            return
        actor, run_id = current["actor"], current["runId"]
        native.validate_window(current["nativeWindow"])
        if current["status"] == "opening":
            current.update(status="waiting", message="已连接你现有的百应窗口，正在核对本商品入口。",
                           workerPid=os.getpid(), loginVerified=True, canOpenProduct=True, heartbeat=time.time())
            store.save(folder, current)
    last_check = 0
    while True:
        handling = None
        with store.lock(folder):
            state = store.read(folder)
            if (state.get("browserId") != browser_id or state.get("actor") != actor
                    or state.get("status") not in store.LIVE | {"ready"}):
                return
            run_id = state["runId"]
            if time.monotonic() - last_check > 5:
                state.update(heartbeat=time.time(), expires=time.time() + store.TIME_LIMIT)
                store.save(folder, state)
        try:
            window = state["nativeWindow"]
            promotion = state.get("verifiedPromotionId") or state.get("initialPromotionId")
            if state["status"] == "waiting" and (state.get("openPromotionId") or state.get("readRequested")):
                handling = "navigate"
                if not promotion:
                    raise ApiError(409, "本商品推广编号尚未核实，请先在原百应窗口打开本商品详情。")
                native.invoke("navigate", window, sku=state["sku"], promotion_id=promotion)
                with store.lock(folder):
                    next_state = store.read(folder)
                    if next_state.get("runId") == run_id:
                        next_state.pop("openPromotionId", None)
                        next_state.update(message="已在原百应窗口打开本商品，保持窗口即可核对榜单。")
                        if next_state.pop("readRequested", False):
                            next_state.update(status="checking", message="正在核对本商品并读取结算金额榜。")
                        store.save(folder, next_state)
                        state = next_state
            if state["status"] == "checking":
                handling = "capture"
                if not promotion:
                    raise ApiError(409, "本商品推广编号尚未核实，请先在原百应窗口打开本商品详情。")
                result = native.invoke("capture", window, sku=state["sku"], promotion_id=promotion)
                report = native.snapshot(result["report"], state["sku"], promotion)
                if not store.publish(folder, run_id, report, {}):
                    raise ApiError(409, "本次榜单未通过保存校验，请保持原榜单后重新核对。")
            elif time.monotonic() - last_check > 5:
                handling = "inspect"
                last_check = time.monotonic()
                result = native.invoke("inspect", window)
                native.validate_window(result["window"])
                expired = result.get("loginExpired") is True
                store.update(folder, run_id, {"waiting", "ready"}, state["status"],
                             "百应原窗口提示登录不可用，请在原窗口检查账号状态。" if expired else state["message"],
                             loginVerified=bool(result["window"].get("loggedIn") and not expired), loginExpired=expired)
        except ApiError as error:
            code = error.details.get("nativeCode")
            if code == "window_closed":
                store.update(folder, run_id, store.LIVE | {"ready"}, "error", "原百应窗口已关闭，请打开原窗口后重新连接。")
                return
            if handling == "inspect" and code in {"wrong_page", "page_unavailable", "address_unavailable"}:
                # The same window can host the workbench tab. Switching away
                # from Buyin is not a connection failure: keep the pending
                # request and the last verified message until an explicit read.
                last_check = time.monotonic()
            else:
                expiry = {"loginVerified": False, "loginExpired": True} if code == "login_expired" else {}
                store.update(folder, run_id, {"checking", "waiting"}, "waiting", error.message,
                             openPromotionId=None, readRequested=False, nativeFailure=error.details, **expiry)
                last_check = time.monotonic()
        time.sleep(.5)


if __name__ == "__main__":
    browser_id, folder = sys.argv[1], Path(sys.argv[2])
    try:
        run(browser_id, folder)
    except Exception:
        state = store.get(folder / "setup.json")
        if state.get("browserId") == browser_id:
            store.update(folder, state["runId"], store.LIVE | {"ready"}, "error",
                         "原百应窗口连接中断，请保留原窗口后重新连接。")
