"""Resume an opted-in research task after its operator has confirmed a usable Buyin session."""
import asyncio
import logging

from app.core import buyin_remote, buyin_setup_store
from app.core.research import runs as research_runs, store as research_store
from app.core.errors import ApiError

logger = logging.getLogger(__name__)
_observers: dict[str, asyncio.Task] = {}


async def _watch(folder, run_id, task_id, user):
    session_id = getattr(user, "session_id", None)
    retries = 0
    try:
        async with asyncio.timeout(buyin_setup_store.TIME_LIMIT if session_id else 120):
            while True:
                state = await asyncio.to_thread(buyin_setup_store.observe_confirmation, folder, run_id, task_id, user.id,
                                                workbench_session=session_id)
                if state == "ready":
                    try:
                        task = await research_store.read(task_id)
                        metric = await asyncio.to_thread(buyin_remote.requested_ranking, folder, run_id, task_id, user.id,
                                                         workbench_session=session_id)
                        if metric:
                            if not await research_runs.has_permissions(user.id, "buyin"):
                                raise ApiError(403, "没有读取百应榜单的权限。")
                            await research_runs.start(task_id, "buyin", task["revision"], user, ranking_metric=metric)
                        else:
                            await research_runs.resume_after_input(task, user, authorization=True)
                        return
                    except ApiError as exc:
                        if exc.status not in (409,503):
                            raise
                        # The collector may not see the profile yet, or a concurrent input won the task revision.
                        await asyncio.to_thread(buyin_setup_store.retry_confirmation, folder, run_id, task_id, user.id,
                                                workbench_session=session_id)
                        retries += 1
                        if retries >= 5:
                            logger.warning("Buyin confirmed-run observer exhausted retries (%s)", exc.status)
                            return
                        await asyncio.sleep(1.5)
                        continue
                    except (Exception, asyncio.CancelledError):
                        await asyncio.to_thread(buyin_setup_store.retry_confirmation, folder, run_id, task_id, user.id,
                                                workbench_session=session_id)
                        raise
                if state != "checking":
                    return
                await asyncio.sleep(.5)
    except Exception as error:
        logger.warning("Buyin confirmed-run observer ended (%s)", type(error).__name__)


def start(run_id, task_id, user):
    if run_id in _observers:
        return
    worker = asyncio.create_task(_watch(buyin_setup_store.directory(), run_id, task_id, user))
    _observers[run_id] = worker
    worker.add_done_callback(lambda _: _observers.pop(run_id, None))


async def shutdown():
    pending = list(_observers.values())
    for worker in pending:
        worker.cancel()
    await asyncio.gather(*pending, return_exceptions=True)