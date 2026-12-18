"""Launch and control one local operator-owned official Buyin authorization window."""
import ctypes
import importlib.util
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from filelock import Timeout
from sqlalchemy import text

from app.core import buyin_product_entry
from app.core import buyin_setup_store as store
from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.research.sources import buyin_sku

NO_DESKTOP = "当前 API 主机没有可用的本机桌面。可在设置中连接授权百应 HTTP 接口，或在本步导入百应 CSV/XLSX。"
NEED_HTTPS = "请使用 HTTPS 测试地址打开百应授权窗口。"
HELPER = store.ROOT / "services" / "sources" / "buyin_setup_browser.py"
NATIVE_HELPER = store.ROOT / "services" / "sources" / "buyin_native_worker.py"
_children = {}
_CHILDREN_LOCK = threading.Lock()


def shutdown():
    with _CHILDREN_LOCK:
        items = list(_children.items())
        _children.clear()
    for _, child in items:
        if child.poll() is not None:
            continue
        try:
            child.terminate()
        except OSError:
            continue
    deadline = time.monotonic() + 3
    for _, child in items:
        if child.poll() is not None:
            continue
        remaining = max(0.0, deadline - time.monotonic())
        try:
            child.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            try:
                child.kill()
            except OSError:
                pass


def worker_alive(state):
    key = state.get("browserId") or state.get("runId")
    with _CHILDREN_LOCK:
        child = _children.get(key)
    if child is not None:
        return child.poll() is None
    pid = state.get("workerPid")
    if not isinstance(pid, int) or pid <= 0 or time.time() - state.get("heartbeat", 0) > 120:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
    finally:
        kernel.CloseHandle(handle)


def browser_helper_available():
    return HELPER.is_file() and importlib.util.find_spec("playwright") is not None


def desktop():
    existing = settings.buyin_browser_mode == "existing"
    if not (NATIVE_HELPER.is_file() if existing else browser_helper_available()):
        return False
    if settings.buyin_browser_mode == "remote":
        return True
    if existing and os.name != "nt":
        return False
    if os.name != "nt":
        return bool(os.environ.get("DISPLAY") and not Path("/.dockerenv").exists())
    from ctypes import wintypes
    station = ctypes.windll.user32.GetProcessWindowStation
    station.restype = wintypes.HANDLE
    flags = (wintypes.DWORD * 3)()
    size = wintypes.DWORD()
    return bool(ctypes.windll.user32.GetUserObjectInformationW(
        wintypes.HANDLE(station()), 1, ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(size)) and flags[2] & 1)


async def task_identity(task_id):
    async with session_factory() as session:
        row = (await session.execute(text("""SELECT payload->>'productUrl',payload->>'resolvedProductUrl',
            payload->>'productName',payload->>'manualSku'
            FROM product_research WHERE id=:id AND payload->>'deletedAt' IS NULL"""), {"id": task_id})).first()
    if not row:
        raise ApiError(404, "找不到该研究任务。")
    sku = buyin_sku({"productUrl":row[0],"resolvedProductUrl":row[1],"manualSku":row[3]})
    if not sku:
        raise ApiError(409, "请先用当前商品的抖音商品详情链接完成商品解析，以便核对百应榜单。")
    return sku, row[2]


async def task_sku(task_id):
    sku, _ = await task_identity(task_id)
    return sku


def _configured(folder, sku):
    pointer = store.get(folder / "active.json").get("profile","")
    if not isinstance(pointer,str) or re.fullmatch(r"[a-f0-9]{32}",pointer) is None:
        return False
    profile = folder / "profiles" / pointer
    if not (profile / "storage-state.json").is_file():
        return False
    if (profile / "report-url.txt").is_file():
        return True
    binding = store.get(profile / "report-binding.json")
    return bool(sku and binding.get("mode") == "product" and binding.get("productId") == sku)


def _resume_promotion(folder, state):
    if (state.get("status") != "error" or not state.get("readInterrupted") or state.get("loginExpired")
            or not store.login_file(folder, state.get("actor"), state.get("workbenchSession"))):
        return None
    promotion = state.get("verifiedPromotionId") or state.get("initialPromotionId")
    return promotion if buyin_product_entry.promotion_page(promotion) else None


def require_read_access(actor, sku, workbench_session, *, state=None):
    if state is None:
        state = store.get(store.directory() / "setup.json")
    scope = workbench_session if state.get("remoteBrowser") else None
    if not (state.get("remoteBrowser") or state.get("automaticRead")) or not store.owned_by(state, actor, scope):
        return
    if state.get("pageIssue") == "rate_limit":
        raise ApiError(429, "百应提示访问频繁，已暂停此授权会话的榜单读取。可在官方访问恢复后重新核验，或导入已授权的 GMV 明细。")
    if state.get("pageIssue") == "permission" and state.get("sku") == sku:
        raise ApiError(403, "百应提示当前身份无权查看本商品榜单。请核对官方角色权限，或导入已授权的 GMV 明细。")


def _view(folder, state, task_id, actor, available, sku=None, *, remote=False, unavailable=NO_DESKTOP,
          workbench_session=None):
    same_actor = store.owned_by(state, actor, workbench_session)
    visible = same_actor and (not task_id or state.get("taskId") == task_id)
    persistent = state.get("protocol", 1) >= 3
    browser_alive = persistent and same_actor and state.get("status") in store.LIVE | {"ready"} and worker_alive(state)
    expired = bool(same_actor and state.get("loginExpired"))
    existing_window = bool(same_actor and state.get("bridgeMode") == "native")
    default = ("可以连接你当前已登录的百应窗口。" if settings.buyin_browser_mode == "existing"
               else "可以打开服务器上的百应授权窗口。" if remote else "可以在本机打开百应授权窗口。") if available else unavailable
    current_sku = (state.get("sku") if visible else None) if sku is None else (sku or None)
    same_product = bool(visible and current_sku and current_sku == state.get("sku"))
    configured = _configured(folder, current_sku)
    legacy = bool(visible and state.get("status") in store.LIVE and state.get("protocol", 1) < 2)
    complete = visible and state.get("status") == "ready"
    snapshot = bool(same_product and complete and state.get("reportMode") == "snapshot")
    # An observed legacy desktop can report its current login. Only a verified
    # profile can authorize collection or be reused when the browser closes.
    observed_login = legacy and time.time() < state.get("desktopLoginObservedUntil", 0)
    page_issue = state.get("pageIssue")
    show_issue = (visible and (state.get("status") in store.LIVE or page_issue in store.RESTRICTED_PAGE_ISSUES)
                  or same_actor and page_issue == "rate_limit")
    message = state["message"] if visible or show_issue else default
    if observed_login and state.get("status") == "waiting" and "独立核对商品编号" in message:
        message = "当前百应窗口已登录。请在该窗口打开本商品带编号的视频成交榜，再核对榜单。此窗口会在榜单绑定成功时保存登录态。"
    return {"status":state["status"] if visible else "idle", "taskId":state["taskId"] if visible else task_id,
            "runId":state["runId"] if visible else None, "desktopAvailable":available,
            "remoteBrowser":remote and available,
            "configured":configured or snapshot, "productId":current_sku, "legacyWindow":legacy,
            "canOpenProduct":bool(same_product and state.get("canOpenProduct") and state.get("status") == "waiting"),
            "savedLoginAvailable":store.login_file(folder, actor, workbench_session) is not None,
            "pageIssue":page_issue if show_issue else None,
            "canRetryPage":bool(visible and not legacy and state.get("status") == "waiting"
                                and state.get("pageIssue") == "network" and state.get("pageRetryKey")
                                and not state.get("retryRequested")),
            "loginVerified":bool(not expired and ((browser_alive and state.get("loginVerified"))
                                  or not persistent and visible and (state.get("loginVerified") or complete or observed_login))),
            "loginExpired":expired,
            "reusableSession":bool(browser_alive and state.get("loginVerified") and not expired),
            "existingWindow":existing_window,
            "readPending":bool(visible and state.get("readRequested") and state.get("status") in store.LIVE),
            "automaticRead":bool(visible and state.get("automaticRead")),
            "automaticGmvAvailable":available and browser_helper_available(),
            "canResumeRead":bool(remote and available and same_product and _resume_promotion(folder, state)),
            "existingBrowserOnly":settings.buyin_browser_mode == "existing",
            "reportBound":bool(same_product and complete and configured and not snapshot),
            "reportMode":"snapshot" if snapshot else None, "snapshotReady":snapshot,"rankingMetric":state.get("rankingMetric") if visible else None,
            "partial":bool(snapshot and state.get("partial")),"availableRows":state.get("availableRows") if snapshot else None,
            "promotionPageUrl":("https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=" + promotion
                                if same_product and isinstance(promotion := state.get("verifiedPromotionId") or state.get("initialPromotionId"), str)
                                and re.fullmatch(r"[0-9]{1,32}", promotion) else None),
            "message":message}


def _launch(run_id,folder):
    python = store.ROOT / ".venv" / ("Scripts/python.exe" if os.name=="nt" else "bin/python")
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "SYSTEMROOT","WINDIR","PATH","PATHEXT","COMSPEC","TEMP","TMP","TMPDIR","HOME","HOMEPATH","HOMEDRIVE",
        "USERPROFILE","LOCALAPPDATA","APPDATA","PROGRAMDATA","PROGRAMFILES","PROGRAMFILES(X86)","COMMONPROGRAMFILES",
        "PLAYWRIGHT_BROWSERS_PATH","DISPLAY","XAUTHORITY","LANG","XDG_RUNTIME_DIR"}}
    env["PYTHONUTF8"]="1"
    helper = (NATIVE_HELPER if settings.buyin_browser_mode == "existing"
              or store.get(folder / "setup.json").get("bridgeMode") == "native" else HELPER)
    process = subprocess.Popen([str(python) if python.is_file() else sys.executable, str(helper), run_id, str(folder)],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
    with _CHILDREN_LOCK:
        _children[run_id] = process
    return process.pid


def _open_window(folder, task_id, actor, sku, promotion_id, *, remote, native_window=None, ranking_metric=None,
                 automatic=False, workbench_session=None):
    run_id = uuid.uuid4().hex
    now = time.time()
    state = {"runId":run_id,"browserId":run_id,"taskId":task_id,"sku":sku,"actor":actor,"status":"opening","protocol":3,
             "initialPromotionId":promotion_id,"expires":now+store.TIME_LIMIT,"heartbeat":now,
             "message":"正在打开官方百应登录窗口。"}
    if remote:
        state.update(remoteBrowser=True, remoteActivityAt=now)
        if workbench_session is not None:
            state["workbenchSession"] = workbench_session
    if ranking_metric:
        state.update(readRequested=True, requestedRankingMetric=ranking_metric,
                     message="正在恢复本商品的百应授权窗口，登录核验通过后继续读取。")
    if automatic:
        state.update(automaticRead=True, message="正在打开百应授权窗口，登录后将自动核对并读取榜单。")
    if native_window:
        state.update(protocol=4, bridgeMode="native", nativeWindow=native_window,
                     message="正在连接你现有的百应窗口。")
        if promotion_id:
            state.update(openPromotionId=promotion_id, verifiedPromotionId=promotion_id)
    store.save(folder, state)
    try:
        pid = _launch(run_id, folder)
        if type(pid) is int:
            state["workerPid"] = pid
            store.save(folder, state)
    except OSError:
        if remote:
            store.retire_remote_window(folder, state, "暂时无法打开服务器上的百应授权窗口，请稍后重试。")
        else:
            state.update(status="error", message="未能打开授权窗口，请检查本机 Playwright 和 Edge。")
            store.save(folder, state)
    return state


def wait_for_closed_profile(folder, actor, timeout=25):
    deadline = time.monotonic() + timeout
    while True:
        with store.lock(folder):
            prior = store.read(folder)
            closing = (prior.get("actor") == actor and prior.get("protocol", 1) >= 3
                       and prior.get("status") in {"cancelled", "error"} and worker_alive(prior))
        if not closing:
            return
        if time.monotonic() >= deadline:
            raise ApiError(409, "原百应窗口正在关闭，请稍后重试；已保存的登录会话会继续保留。")
        # The old helper needs this lock to observe cancellation and close Chromium.
        time.sleep(.1)


def operation(action, task_id, actor, run_id=None, sku=None, promotion_id=None, *, secure=False, ranking_metric=None,
              workbench_session=None, product_name=None):
    folder = store.directory()
    remote = settings.buyin_browser_mode == "remote"
    workbench_session = workbench_session if remote else None
    authorization = task_id == store.AUTHORIZATION_TASK_ID and action in {"start", "status"}
    available = (not remote or secure) and desktop()
    unavailable = NEED_HTTPS if remote and not secure else NO_DESKTOP
    supported = bool(remote and available and workbench_session)

    def view(state):
        result = _view(folder, state, None if authorization else task_id, actor, available, sku,
                       remote=remote, unavailable=unavailable, workbench_session=workbench_session)
        if authorization:
            result.update(supported=supported, authorized=supported and result["savedLoginAvailable"])
        return result

    if remote and not secure and action != "status":
        raise ApiError(403, NEED_HTTPS)
    if authorization and not supported:
        return view({})
    if action=="start" and not available:
        raise ApiError(409, unavailable)
    automatic = action == "start" and ranking_metric == "gmv"
    if automatic and settings.buyin_browser_mode == "existing":
        # The existing-window deployment must never open a second login
        # browser: it can only read the settlement board from the user's window.
        raise ApiError(409, "现有百应窗口模式只读取结算金额榜；GMV 榜请导入官方明细或切换到远程授权模式。")
    if automatic and not browser_helper_available():
        raise ApiError(409, "当前主机缺少百应读取组件。请使用已授权的 GMV 明细。")
    if action=="status" and not (folder / "setup.json").is_file():
        return view({})
    try:
        if action=="start":
            store.private_dir(folder)
            if workbench_session is None:
                wait_for_closed_profile(folder, actor)
        existing_only = settings.buyin_browser_mode == "existing"
        candidate = None
        if action == "start" and existing_only:
            prior = store.get(folder / "setup.json")
            if not (prior.get("protocol", 1) >= 3 and prior.get("bridgeMode") == "native" and worker_alive(prior)):
                from app.core.buyin_native import find_existing
                candidate = find_existing()
        with store.lock(folder):
            state = store.read(folder)
            if automatic or action == "confirm":
                require_read_access(actor, sku, workbench_session, state=state)
            if state.get("status") == "ready" and state.get("protocol", 1) < 2:
                store.adopt_legacy_login(folder, state)
            with _CHILDREN_LOCK:
                tracked = list(_children.items())
            for key, child in tracked:
                if child.poll() is not None:
                    with _CHILDREN_LOCK:
                        if _children.get(key) is child:
                            del _children[key]
                    if (state.get("browserId") or state.get("runId"))==key and state.get("status") in store.LIVE | {"ready"}:
                        if state.get("remoteBrowser") and state["status"] in store.LIVE:
                            store.retire_remote_window(folder, state)
                        elif not state.get("remoteBrowser"):
                            state.update(status="error", readRequested=False, message="授权浏览器已关闭，请重新打开。")
                            state.pop("openPromotionId", None)
                            store.save(folder,state)
            starting = (state.get("status") == "opening" and not state.get("workerPid")
                        and time.time() - state.get("heartbeat", 0) < 25)
            if (state.get("status") in store.LIVE
                    and (state.get("remoteBrowser") or state.get("protocol", 1) >= 3)
                    and not starting and not worker_alive(state)):
                if state.get("remoteBrowser"):
                    store.retire_remote_window(folder, state)
                else:
                    state.update(status="error", readRequested=False, message="授权浏览器已关闭，请重新打开。")
                    state.pop("openPromotionId", None)
                    store.save(folder, state)
            owner = store.owned_by(state, actor, workbench_session)
            if action=="start":
                persistent = state.get("protocol", 1) >= 3
                phase = state.get("status")
                live = phase in store.LIVE or persistent and phase == "ready"
                alive = persistent and live and worker_alive(state)
                if authorization:
                    if store.login_file(folder, actor, workbench_session):
                        return view(state)
                    if owner and live and (alive or starting):
                        if phase == "ready":
                            state.update(status="waiting", loginVerified=False, remoteActivityAt=time.time(),
                                         message=store.AUTHORIZATION_LOGIN_MESSAGE)
                            state.pop("pageIssue", None)
                            store.save(folder, state)
                        return view(state)
                if remote and workbench_session is not None and not owner and state.get("actor") == actor and live and phase != "checking":
                    store.retire_remote_window(folder, state, "工作台已重新登录，请在新的百应窗口扫码。")
                    live = alive = False
                native = state.get("bridgeMode") == "native"
                same_browser = bool(state.get("remoteBrowser")) == remote and native == existing_only
                reusable = owner and alive and same_browser
                switch_local_reader = (not remote and owner and not same_browser and phase == "waiting"
                                       and not (state.get("readRequested") or state.get("openPromotionId")))
                recent = time.time() - state.get("heartbeat", 0) < 120
                if live and not owner and (not persistent or alive or state.get("status") in {"opening","checking"} and recent):
                    raise ApiError(409, "本机已有其他管理员的百应窗口，请完成或关闭后重试。")
                if remote and owner and phase == "opening" and state.get("taskId") == store.AUTHORIZATION_TASK_ID and not authorization and (alive or starting):
                    # The initializing helper still needs the ID it was launched with.
                    state.update(taskId=task_id, sku=sku, initialPromotionId=promotion_id, remoteActivityAt=time.time())
                    store.save(folder, state)
                elif reusable:
                    changed = state.get("taskId") != task_id or state.get("sku") != sku or state.get("status") == "ready"
                    if changed:
                        if state.get("status") not in {"waiting", "ready"} or (
                                (automatic or state.get("automaticRead")) and state.get("readRequested")):
                            raise ApiError(409, "原百应窗口正在核对榜单，完成后即可切换商品，无需重新扫码。")
                        kept = {key: state[key] for key in ("browserId", "workerPid", "loginVerified", "loginExpired", "restoredReportProfile", "bridgeMode", "nativeWindow", "remoteBrowser", "workbenchSession") if key in state}
                        state = {**kept,"runId":uuid.uuid4().hex,"taskId":task_id,"sku":sku,"actor":actor,"protocol":state.get("protocol",3),
                                 "status":"waiting","initialPromotionId":promotion_id,"canOpenProduct":True,
                                 "expires":time.time()+store.TIME_LIMIT,"heartbeat":time.time(),
                                 "message":"已复用此管理员的百应会话，正在原窗口切换本商品榜单。"}
                        if remote:
                            state["remoteActivityAt"] = state["heartbeat"]
                        if promotion_id:
                            state.update(openPromotionId=promotion_id, verifiedPromotionId=promotion_id)
                        store.save(folder,state)
                    elif promotion_id and state.get("verifiedPromotionId") != promotion_id:
                        # Same task and SKU, but the operator just supplied the
                        # official promotion page. Keep the attached worker and
                        # let it navigate there before the read request.
                        state.update(initialPromotionId=promotion_id, verifiedPromotionId=promotion_id,
                                     canOpenProduct=True)
                        if not automatic:
                            state.update(openPromotionId=promotion_id,
                                         message="正在原百应窗口打开本商品的推广详情。")
                        store.save(folder,state)
                elif (state.get("status") in store.LIVE and (not persistent or state.get("status") in {"opening","checking"} and recent)
                      and not switch_local_reader):
                    if not owner or state.get("taskId") != task_id or not same_browser:
                        raise ApiError(409, "本机已有其他授权窗口，完成或关闭后可重试。")
                else:
                    if existing_only and not candidate:
                        raise ApiError(409, "请在 Edge 或 Chrome 中保持一个已登录的百应页面打开（后台标签页也可以），再点击连接；工作台不会另外弹出登录窗口。")
                    state = _open_window(folder, task_id, actor, sku, promotion_id, remote=remote,
                                         native_window=candidate if existing_only else None,
                                         ranking_metric=ranking_metric if automatic else None, automatic=automatic,
                                         workbench_session=workbench_session)
                if automatic:
                    if not store.owned_by(state, actor, workbench_session) or (state.get("taskId"), state.get("sku")) != (task_id, sku):
                        raise ApiError(409, "授权窗口或本期商品已变更，请刷新后重试。")
                    pending = state.get("readRequested") or state.get("status") == "checking"
                    if pending and state.get("requestedRankingMetric") != ranking_metric:
                        raise ApiError(409, "百应窗口已有正在核对的榜单，请等待本次读取完成。")
                    if state["status"] in {"opening", "waiting"} and not (pending and state.get("automaticRead")):
                        if promotion_id:
                            state["initialPromotionId"] = promotion_id
                        state.pop("readFailure", None)
                        state.pop("manualRead", None)
                        state.pop("openPromotionId", None)
                        state.update(automaticRead=True, readRequested=True, requestedRankingMetric=ranking_metric, remoteActivityAt=time.time(),
                                     message=store.AUTO_CHECKING_MESSAGE if state.get("loginVerified") else store.AUTO_LOGIN_MESSAGE)
                        store.save(folder, state)
                    if product_name and not state.get("initialPromotionId") and state.get("productName") != product_name:
                        state["productName"] = product_name
                        store.save(folder, state)
            elif action in ("cancel","confirm"):
                if not owner or (state.get("runId"),state.get("taskId")) != (run_id,task_id):
                    raise ApiError(409, "授权窗口已更换或属于另一位操作人，请刷新。")
                if action=="cancel" and state["status"] in store.LIVE | ({"ready"} if state.get("protocol",1)>=3 else set()):
                    state.update(status="cancelled",message="已取消本次授权。")
                    store.save(folder,state)
                elif action=="confirm":
                    if sku != state["sku"]:
                        raise ApiError(409,"当前任务的商品已改变，请重新打开授权窗口。")
                    if remote and available and ranking_metric and (promotion := _resume_promotion(folder, state)):
                        state = _open_window(folder, task_id, actor, sku, promotion, remote=True,
                                             ranking_metric=ranking_metric, workbench_session=workbench_session)
                        return view(state)
                    if state["status"] not in ("waiting","checking","ready"):
                        raise ApiError(409,"请先在本机打开官方百应窗口并完成登录。")
                    if ranking_metric and (not (state.get("remoteBrowser") or state.get("automaticRead"))
                                           or state["status"] != "waiting"
                                           or not state.get("loginVerified") or state.get("loginExpired")
                                           or not worker_alive(state)):
                        raise ApiError(409, "请先在当前百应授权窗口完成官方登录，再读取所选榜单。")
                    if state["status"]=="waiting":
                        if promotion_id:
                            state["verifiedPromotionId"] = promotion_id
                        if ranking_metric:
                            state["requestedRankingMetric"] = ranking_metric
                            if state.get("automaticRead"):
                                state["manualRead"] = True
                        elif not state.get("automaticRead"):
                            state.pop("requestedRankingMetric", None)
                        state.pop("remoteInput", None)
                        state.pop("readFailure", None)
                        state.update(status="checking",message=store.CHECKING_MESSAGE)
                        store.save(folder,state)
            result = view(state)
            if action == "status" and not authorization and result["runId"] and (result["status"] in ("checking", "ready") or result["readPending"]):
                # Reattach the observer when there is a live or already captured read to dispatch.
                result["_resumePending"] = not state.get("resumeDispatched")
            return result
    except (OSError, Timeout, RuntimeError) as exc:
        raise ApiError(503,"无法安全访问本机授权目录，请检查目录权限后重试。") from exc