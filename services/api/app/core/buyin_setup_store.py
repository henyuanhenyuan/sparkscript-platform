"""Private on-disk handoff between local Windows API workers and the isolated browser."""
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from filelock import FileLock

ROOT = Path(__file__).resolve().parents[4]
LIVE = {"opening", "waiting", "checking"}
RESTRICTED_PAGE_ISSUES = {"rate_limit", "permission"}
TIME_LIMIT = 60 * 60
REMOTE_SCAN_TIMEOUT = 15 * 60
REMOTE_IDLE_TIMEOUT = 5 * 60
AUTHORIZATION_TASK_ID = "account-authorization"
AUTHORIZATION_LOGIN_MESSAGE = "请在百应官方窗口扫码并进入工作台。完成后，本次工作台登录内可直接读取商品榜单。"
AUTHORIZED_MESSAGE = "百应授权已完成，本次工作台登录内可直接读取商品榜单。"
CHECKING_MESSAGE = "正在确认百应登录，并核对本商品的视频成交榜。"
AUTO_LOGIN_MESSAGE = "请在百应官方窗口扫码。登录核验通过后，将自动核对并读取本商品成交金额榜。"
AUTO_CHECKING_MESSAGE = "正在自动核对本商品的近30天成交金额（GMV）榜单。"


def directory():
    from app.core.config import settings
    configured = os.environ.get("BUYIN_AUTH_DIR") or settings.buyin_auth_dir
    state = os.environ.get("RPA_BUYIN_STATE") or settings.rpa_buyin_state
    return (ROOT / (configured or (Path(state).parent if state else "var/buyin"))).resolve()


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)
        return
    import ntsecuritycon
    import win32api
    import win32con
    import win32security as sec
    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        owner = sec.GetTokenInformation(token, sec.TokenUser)[0]
    finally:
        token.Close()
    acl = sec.ACL()
    for sid in (owner, sec.ConvertStringSidToSid("S-1-5-18"), sec.ConvertStringSidToSid("S-1-5-32-544")):
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3, ntsecuritycon.FILE_ALL_ACCESS, sid)
    sec.SetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION,
                             None, None, acl, None)


def put(path, value):
    fd, name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as out:
            out.write(value)
            out.flush()
            os.fsync(out.fileno())
        for attempt in range(5):
            try:
                os.replace(name, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        Path(name).unlink(missing_ok=True)


def get(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def lock(folder):
    return FileLock(str(folder / "setup.lock"), timeout=6)


def save(folder, state):
    put(folder / "setup.json", json.dumps(state, ensure_ascii=False))


def owned_by(state, actor, workbench_session=None):
    return state.get("actor") == actor and state.get("workbenchSession") == workbench_session


def retire_remote_window(folder, state, message="百应授权窗口已中断。可重新打开窗口，并用已经保存的专用会话继续核对。"):
    interrupted = state["status"] == "checking" or state.get("readRequested") is True
    restricted = state.get("pageIssue") in RESTRICTED_PAGE_ISSUES
    if restricted:
        message = state.get("message") or message
    elif not interrupted and not state.get("loginExpired") and state.get("readFailure"):
        message = state["readFailure"]
    state.update(status="error", loginVerified=False, readInterrupted=interrupted, message=message)
    for field in ("remoteInput", "remoteViewedAt", "readRequested", "retryRequested"):
        state.pop(field, None)
    if not restricted:
        state.pop("pageIssue", None)
    save(folder, state)


def read(folder):
    state = get(folder / "setup.json")
    now = time.time()
    status = state.get("status")
    if status in LIVE and now > state["heartbeat"] + TIME_LIMIT:
        if state.get("remoteBrowser"):
            retire_remote_window(folder, state)
        else:
            state.update(status="error", message="本机授权窗口已断开一小时，请重新打开。")
            save(folder, state)
    elif state.get("remoteBrowser") and status in {"waiting", "ready"}:
        activity = state.get("remoteActivityAt", state.get("heartbeat", now))
        scan_pending = status == "waiting" and (not state.get("loginVerified") or state.get("loginExpired"))
        if scan_pending and now - activity > REMOTE_SCAN_TIMEOUT:
            retire_remote_window(folder, state, "百应扫码窗口已超时，请重新打开后扫码。")
        elif not scan_pending and now - max(activity, state.get("remoteViewedAt", 0)) > REMOTE_IDLE_TIMEOUT:
            if status == "waiting":
                retire_remote_window(folder, state, "百应窗口已因长时间无操作关闭，可用本次已保存的授权继续。")
            else:
                state.update(status="cancelled", message="百应窗口已因长时间无操作关闭，已保存的数据和授权仍可使用。")
                state.pop("remoteInput", None)
                save(folder, state)
    return state


def update(folder, run_id, allowed, status, message, **extras):
    with lock(folder):
        state = read(folder)
        if state.get("runId") != run_id or state.get("status") not in allowed:
            return False
        state.update(status=status, message=message, heartbeat=time.time(), **extras)
        save(folder, state)
        return True


def advance_restored_read(folder, run_id, deadline):
    """Resume the operator's requested read only after the new official window verifies its login."""
    with lock(folder):
        state = read(folder)
        automatic = state.get("automaticRead") is True
        if (state.get("runId") != run_id or state["status"] != "waiting"
                or not (state.get("remoteBrowser") or automatic) or not state.get("readRequested")):
            return False
        issue = state.get("pageIssue")
        if issue == "network" and automatic:
            return False
        if issue:
            state.pop("readRequested")
        elif state.get("loginVerified") and not state.get("loginExpired"):
            state.pop("readRequested")
            state.pop("remoteInput", None)
            state.update(status="checking", message=AUTO_CHECKING_MESSAGE if automatic else CHECKING_MESSAGE,
                         heartbeat=time.time())
        elif automatic:
            return False
        elif state.get("loginExpired"):
            state.pop("readRequested")
        elif time.monotonic() >= deadline:
            state.pop("readRequested")
            state["message"] = "已恢复百应窗口，官方登录仍需核验。请在窗口确认账号状态，再点击读取本榜。"
        else:
            return False
        save(folder, state)
        return state["status"] == "checking"


def _actor_index(folder, actor, workbench_session=None):
    scope = actor if workbench_session is None else json.dumps([actor, workbench_session])
    digest = hashlib.sha256(scope.encode("utf-8")).hexdigest()
    return folder / "logins" / (digest + ".json")


def _session_path(folder, selection, actor, workbench_session=None):
    if not isinstance(selection, dict):
        return None
    run = selection.get("profile", "")
    if not owned_by(selection, actor, workbench_session) or not isinstance(run, str) or not re.fullmatch(r"[a-f0-9]{32}", run):
        return None
    kind = selection.get("sourceKind", "session")
    if kind not in ("session", "profile"):
        return None
    path = folder / ("profiles" if kind == "profile" else "sessions") / run / "storage-state.json"
    return path if path.is_file() else None


def login_entry(folder, actor, workbench_session=None):
    """A saved remote authorization is only reusable in the login that verified it."""
    if not isinstance(actor, str) or not actor:
        return None, False
    selection = get(_actor_index(folder, actor, workbench_session))
    if selection.get("expired") is True:
        return None, False
    path = _session_path(folder, selection, actor, workbench_session)
    if path is None and workbench_session is None:
        selection = get(folder / "login.json")
        path = _session_path(folder, selection, actor)
    return path, bool(path and selection.get("entryRole") == "creator")


def login_file(folder, actor, workbench_session=None):
    return login_entry(folder, actor, workbench_session)[0]


def adopt_legacy_login(folder, state):
    """While holding setup.lock, adopt the exact approved legacy report profile for its actor."""
    actor, run = state.get("actor"), state.get("runId")
    if (state.get("protocol", 1) != 1 or state.get("status") != "ready" or not isinstance(actor, str)
            or not actor or not isinstance(run, str) or not re.fullmatch(r"[a-f0-9]{32}", run)):
        return False
    if get(folder / "active.json").get("profile") != run:
        return False
    selection = {"profile": run, "actor": actor, "sourceKind": "profile"}
    if not _session_path(folder, selection, actor) or not (folder / "profiles" / run / "report-url.txt").is_file():
        return False
    previous = get(_actor_index(folder, actor))
    if login_file(folder, actor) or (previous.get("expired") and previous.get("profile") == run):
        return False
    private_dir(folder / "logins")
    put(_actor_index(folder, actor), json.dumps(selection, ensure_ascii=False))
    return True


def mark_login_expired(folder, run_id):
    """Do not reuse a session after the operator's official page explicitly reports expiry."""
    with lock(folder):
        state = read(folder)
        if state.get("runId") != run_id or state.get("status") not in {"waiting", "ready"}:
            return
        actor = state["actor"]
        workbench_session = state.get("workbenchSession")
        index = _actor_index(folder, actor, workbench_session)
        path = login_file(folder, actor, workbench_session)
        selection = get(index)
        expired_profile = path.parent.name if path else selection.get("profile") if owned_by(selection, actor, workbench_session) else None
        if get(folder / "active.json").get("profile") in {expired_profile, state.get("restoredReportProfile")} - {None}:
            put(folder / "active.json", "{}")
        if path:
            private_dir(folder / "logins")
            put(index, json.dumps({**selection, "actor": actor, "profile": path.parent.name, "expired": True}))
            if workbench_session is None and get(folder / "login.json").get("actor") == actor:
                put(folder / "login.json", "{}")
        message = (AUTO_LOGIN_MESSAGE if state.get("automaticRead") and state.get("readRequested")
                   else "官方百应提示登录已过期，请在专用窗口重新登录。")
        if state.get("loginVerified") or state.get("message") != message or not state.get("loginExpired"):
            state.update(loginVerified=False, loginExpired=True, message=message, heartbeat=time.time())
            save(folder, state)


def save_login(folder, run_id, storage, *, waiting=False, creator=False, session_storage=None):
    with lock(folder):
        state = read(folder)
        if state.get("runId") != run_id or state.get("status") != ("waiting" if waiting else "checking"):
            return False
        destination = folder / "sessions" / run_id
        private_dir(destination)
        put(destination / "storage-state.json", json.dumps(storage, ensure_ascii=False))
        if session_storage is not None:
            put(destination / "session-storage.json", json.dumps(session_storage, ensure_ascii=False))
        private_dir(folder / "logins")
        actor = state["actor"]
        workbench_session = state.get("workbenchSession")
        index = _actor_index(folder, actor, workbench_session)
        if workbench_session is None:
            # Preserve profiles from installations with only the legacy pointer.
            old = get(folder / "login.json")
            old_actor = old.get("actor") if isinstance(old, dict) else None
            if isinstance(old_actor, str) and old_actor and _session_path(folder, old, old_actor):
                old_index = _actor_index(folder, old_actor)
                if not old_index.exists():
                    put(old_index, json.dumps(old, ensure_ascii=False))
        metadata = {"profile": run_id, "actor": actor}
        if workbench_session is not None:
            metadata["workbenchSession"] = workbench_session
        previous = get(index)
        if (previous.get("profile") != run_id and _session_path(folder, previous, actor, workbench_session)
                and not previous.get("expired") and get(folder / "active.json").get("profile") == previous.get("profile")):
            state["restoredReportProfile"] = previous["profile"]
        if creator or (previous.get("profile") == run_id and previous.get("entryRole") == "creator" and not previous.get("expired")):
            metadata["entryRole"] = "creator"
        selection = json.dumps(metadata, ensure_ascii=False)
        put(index, selection)
        if workbench_session is None:
            put(folder / "login.json", selection)
        state.update(loginVerified=True, heartbeat=time.time())
        if state.get("remoteBrowser"):
            state["remoteActivityAt"] = state["heartbeat"]
        state.pop("loginExpired", None)
        if waiting:
            state["message"] = (AUTHORIZED_MESSAGE if state.get("taskId") == AUTHORIZATION_TASK_ID
                                else AUTO_CHECKING_MESSAGE if state.get("automaticRead") and state.get("readRequested")
                                else "百应专用登录已在本机为您留存。请在本商品详情的「带货内容」打开近30天的视频结算榜，或打开逐视频成交金额榜，再回来确认。")
        save(folder, state)
        return True


def publish(folder, run_id, binding, storage, session_storage=None):
    """Switch the active report only after its account state and evidence binding are durable."""
    with lock(folder):
        state = read(folder)
        if state.get("runId") != run_id or state.get("status") != "checking":
            return False
        if isinstance(binding,dict) and binding.get("mode") == "snapshot":
            from app.core.buyin_snapshots import publish_snapshot
            metadata = publish_snapshot(folder, state, binding)
            if not metadata:
                return False
            metric = "本品结算金额" if binding.get("rankingMetric") == "settlement" else "成交金额"
            period=metadata.get("periodLabel") or f"{metadata['periodStart']} 至 {metadata['periodEnd']}"
            count=metadata.get("availableRows",10)
            progress=f"{count} 条视频{metric}排名（{count}/10，待补齐）" if metadata.get("partial") else f"十条视频{metric}排名"
            state.update(status="ready", loginVerified=True, reportBound=False, reportMode="snapshot",
                         snapshotId=run_id, heartbeat=time.time(),
                         availableRows=count, partial=metadata.get("partial",False),
                         rankingMetric=metadata["rankingMetric"], message=f"已保存本商品 {period} 的{progress}。")
            if state.get("remoteBrowser"):
                state["remoteActivityAt"] = state["heartbeat"]
            save(folder,state)
            return True
        destination = folder / "profiles" / run_id
        private_dir(destination)
        try:
            # A helper that was already running on upgrade uses the original string contract.
            if isinstance(binding, str):
                put(destination / "report-url.txt", binding)
            elif binding.get("mode") == "template" and binding.get("productId") == state.get("sku"):
                put(destination / "report-url.txt", binding["template"])
            elif binding.get("mode") == "product" and binding.get("productId") == state.get("sku"):
                put(destination / "report-binding.json", json.dumps(binding, ensure_ascii=False))
            else:
                return False
            put(destination / "storage-state.json", json.dumps(storage, ensure_ascii=False))
            if session_storage is not None:
                put(destination / "session-storage.json", json.dumps(session_storage, ensure_ascii=False))
            put(folder / "active.json", json.dumps({"profile": run_id}))
        except OSError:
            (destination / "storage-state.json").unlink(missing_ok=True)
            raise
        state.update(status="ready", loginVerified=True, reportBound=True,
                     message="百应账号已登录，本商品的 GMV 视频榜单已核对，可以读取排名。", heartbeat=time.time())
        if state.get("remoteBrowser"):
            state["remoteActivityAt"] = state["heartbeat"]
        save(folder,state)
        return True


def observe_confirmation(folder, run_id, task_id, actor, *, workbench_session=None):
    """Only one confirming API worker may dispatch a verified authorization."""
    with lock(folder):
        state = read(folder)
        owner = owned_by(state, actor, workbench_session if state.get("remoteBrowser") else None)
        if not owner or (state.get("runId"), state.get("taskId")) != (run_id, task_id):
            return "finished"
        if state["status"] == "checking" or state["status"] in {"opening", "waiting"} and state.get("readRequested"):
            return "checking"
        if state["status"] == "ready" and not state.get("resumeDispatched"):
            state["resumeDispatched"] = True
            save(folder,state)
            return "ready"
        return "finished"


def retry_confirmation(folder, run_id, task_id, actor, *, workbench_session=None):
    with lock(folder):
        state = read(folder)
        owner = owned_by(state, actor, workbench_session if state.get("remoteBrowser") else None)
        if owner and (state.get("runId"), state.get("taskId"), state.get("status")) == (run_id, task_id, "ready"):
            state.pop("resumeDispatched", None)
            save(folder, state)
