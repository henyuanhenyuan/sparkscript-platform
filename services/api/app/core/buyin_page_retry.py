"""One explicit retry of the operator's current official GET page."""
import time

from app.core import buyin_setup, buyin_setup_store as store
from app.core.errors import ApiError


def request_retry(task_id, run_id, actor, *, remote=False, workbench_session=None):
    folder = store.directory()
    if not (folder / "setup.json").is_file():
        raise ApiError(409, "请先打开本任务的官方百应窗口。")
    scope = workbench_session if remote else None
    with store.lock(folder):
        state = store.read(folder)
        if not store.owned_by(state, actor, scope) or (state.get("taskId"), state.get("runId")) != (task_id, run_id):
            raise ApiError(409, "授权窗口已更换或属于其他操作人，请刷新。")
        if (state.get("status") != "waiting" or state.get("pageIssue") != "network"
                or not state.get("pageRetryKey") or state.get("protocol", 1) < 2):
            raise ApiError(409, "当前专用窗口没有可安全重试的网络错误页面。")
        if not state.get("retryRequested"):
            if time.time() - state.get("pageRetryAt", 0) < 5:
                raise ApiError(409, "页面刚刚重试，请等待加载完成。")
            state.update(retryRequested=state["pageRetryKey"], pageRetryAt=time.time(),
                         message="正在原百应授权窗口重新加载当前页面。")
            if remote:
                state["remoteActivityAt"] = state["pageRetryAt"]
            store.save(folder, state)
        return buyin_setup._view(folder, state, task_id, actor, buyin_setup.desktop(),
                                 remote=remote, workbench_session=scope)


