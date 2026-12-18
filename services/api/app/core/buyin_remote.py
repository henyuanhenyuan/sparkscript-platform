"""Private frame and input handoff for the operator's official Buyin browser."""
import os
import re
import tempfile
import time
from pathlib import Path

from app.core import buyin_setup_store as store
from app.core.errors import ApiError

WIDTH, HEIGHT = 1200, 800
VIEW_TTL = 8
_REGION_MARKER = b"region:"
_FRAME_LIMIT = 1_000_000


def frame_path(folder, run_id):
    return folder / f"remote-{run_id}.jpg"


def is_current(path):
    try:
        return time.time() - path.stat().st_mtime <= VIEW_TTL
    except FileNotFoundError:
        return False


def owned(folder, task_id, run_id, actor, workbench_session=None):
    state = store.read(folder)
    if (not state.get("remoteBrowser") or state.get("status") not in store.LIVE
            or (state.get("taskId"), state.get("runId")) != (task_id, run_id)
            or not store.owned_by(state, actor, workbench_session)):
        raise ApiError(404, "找不到当前账号的百应授权窗口。")
    return state


def require_owned(task_id, run_id, actor, *, workbench_session=None):
    folder = store.directory()
    if not folder.is_dir():
        raise ApiError(404, "找不到当前账号的百应授权窗口。")
    with store.lock(folder):
        owned(folder, task_id, run_id, actor, workbench_session)


def frame(task_id, run_id, actor, *, workbench_session=None):
    folder = store.directory()
    if not folder.is_dir():
        raise ApiError(404, "找不到当前账号的百应授权窗口。")
    with store.lock(folder):
        state = owned(folder, task_id, run_id, actor, workbench_session)
        state["remoteViewedAt"] = time.time()
        store.save(folder, state)
        path = frame_path(folder, run_id)
        if not is_current(path):
            return None, None
        try:
            with path.open("rb") as image:
                content = image.read(_FRAME_LIMIT + 64)
        except FileNotFoundError:
            return None, None
        region = None
        if content.startswith(_REGION_MARKER):
            header, _, content = content.partition(b"\n")
            location = header[len(_REGION_MARKER):]
            if not re.fullmatch(rb"[0-9]{1,4}(?:,[0-9]{1,4}){3}", location):
                return None, None
            x, y, width, height = map(int, location.split(b","))
            if not width or not height or x + width > WIDTH or y + height > HEIGHT:
                return None, None
            region = location.decode("ascii")
        return (content, region) if len(content) <= _FRAME_LIMIT else (None, None)


def enqueue(task_id, run_id, actor, command, *, workbench_session=None):
    folder = store.directory()
    if not folder.is_dir():
        raise ApiError(404, "找不到当前账号的百应授权窗口。")
    with store.lock(folder):
        state = owned(folder, task_id, run_id, actor, workbench_session)
        if (state["status"] != "waiting" or not is_current(frame_path(folder, run_id))
                or time.time() - state.get("remoteViewedAt", 0) > VIEW_TTL):
            raise ApiError(409, "请等待百应画面加载后再操作。")
        if command["kind"] == "text" and (not state.get("loginVerified") or state.get("loginExpired")):
            raise ApiError(409, "请先使用百应官方扫码完成登录。")
        if state.get("remoteInput"):
            raise ApiError(409, "上一项窗口操作尚未完成。")
        state["remoteInput"] = command
        state["remoteActivityAt"] = time.time()
        store.save(folder, state)


def take_input(folder, run_id):
    with store.lock(folder):
        state = store.read(folder)
        if state.get("runId") != run_id or state.get("status") != "waiting":
            return None
        command = state.pop("remoteInput", None)
        if command:
            store.save(folder, state)
        if time.time() - state.get("remoteViewedAt", 0) > VIEW_TTL:
            return None
        return command


def save_frame(folder, run_id, content, *, region=None):
    with store.lock(folder):
        state = store.read(folder)
        if (state.get("runId") != run_id or state.get("status") != "waiting"
                or time.time() - state.get("remoteViewedAt", 0) > VIEW_TTL):
            return
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
            # Keep the coordinates and JPEG in the same atomic write.
            if region:
                output.write(_REGION_MARKER + ",".join(map(str, region)).encode("ascii") + b"\n")
            output.write(content)
        try:
            os.replace(output.name, frame_path(folder, run_id))
        finally:
            Path(output.name).unlink(missing_ok=True)


def requested_ranking(folder, run_id, task_id, actor, *, workbench_session=None):
    with store.lock(folder):
        state = store.read(folder)
        scope = workbench_session if state.get("remoteBrowser") else None
        if ((state.get("remoteBrowser") or state.get("automaticRead")) and store.owned_by(state, actor, scope)
                and (state.get("runId"), state.get("taskId"), state.get("status")) == (run_id, task_id, "ready")):
            return state.get("requestedRankingMetric")
    return None
