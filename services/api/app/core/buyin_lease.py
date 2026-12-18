"""Serialize the single Buyin browser window across concurrent research tasks."""
import asyncio
import threading


_lock = threading.Lock()


class _Lease:
    def __init__(self):
        self._acquired = False

    async def __aenter__(self):
        # A thread lock is not tied to one event loop, so tests and worker
        # threads can share the same window safely. Synchronize cancellation
        # and ownership handoff with a per-call lock so cancelling a waiting
        # coroutine can never leak _lock permanently.
        handoff = threading.Lock()
        cancelled = False
        acquired = False

        def _acquire() -> None:
            nonlocal acquired
            while True:
                with handoff:
                    if cancelled:
                        return
                if _lock.acquire(timeout=0.1):
                    with handoff:
                        if cancelled:
                            _lock.release()
                            return
                        acquired = True
                        return

        try:
            await asyncio.to_thread(_acquire)
        except BaseException:
            with handoff:
                cancelled = True
                should_release = acquired
                acquired = False
            if should_release:
                _lock.release()
            raise
        self._acquired = True

    async def __aexit__(self, exc_type, exc, traceback):
        if self._acquired:
            self._acquired = False
            _lock.release()


def lease():
    return _Lease()
