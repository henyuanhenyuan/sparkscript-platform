"""Debounced background reindex: writes mark the index dirty, one rebuild covers them."""

import asyncio
import logging

from app.core.knowledge import rebuild_knowledge

logger = logging.getLogger(__name__)
DEBOUNCE_SECONDS = 10.0

_state: dict = {"pending": False, "task": None, "running": False, "lastError": "", "reason": "", "wake": None}
_lock = asyncio.Lock()


def touch(reason: str = "") -> None:
    _state["pending"] = True
    _state["reason"] = reason or _state["reason"]
    wake = _state.get("wake")
    if isinstance(wake, asyncio.Event):
        wake.set()
    task = _state.get("task")
    if task is not None and not task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _state["task"] = loop.create_task(_run())


async def _run() -> None:
    async with _lock:
        delay = DEBOUNCE_SECONDS
        wake = asyncio.Event()
        _state["wake"] = wake
        try:
            while _state["pending"]:
                wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), timeout=delay)
                    # A fresh write arrived during a long error backoff; reset to debounce.
                    if delay > DEBOUNCE_SECONDS:
                        delay = DEBOUNCE_SECONDS
                        await asyncio.sleep(DEBOUNCE_SECONDS)
                except asyncio.TimeoutError:
                    pass
                if not _state["pending"]:
                    return
                _state["pending"] = False
                _state["running"] = True
                try:
                    await rebuild_knowledge()
                    _state["lastError"] = ""
                    delay = DEBOUNCE_SECONDS
                except Exception as error:  # A local encoder may still be starting, or temporarily unavailable.
                    logger.warning("Knowledge reindex failed (%s): %s", type(error).__name__, error)
                    _state["lastError"] = str(error)
                    _state["pending"] = True
                    delay = min(300.0, delay * 2)
                finally:
                    _state["running"] = False
        finally:
            if _state.get("wake") is wake:
                _state["wake"] = None


async def stop() -> None:
    task = _state.get("task")
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    _state.update(task=None, running=False, wake=None)


def status() -> dict:
    return {
        "pending": bool(_state["pending"]),
        "running": bool(_state["running"]),
        "lastError": _state["lastError"],
        "reason": _state["reason"],
    }
