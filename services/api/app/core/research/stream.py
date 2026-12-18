"""Wake local SSE subscribers after commit, replay persisted pages across processes."""

import asyncio

from sqlalchemy import text

from app.core.errors import ApiError
from app.core.research import store as store


class Subscribers:
    def __init__(self):
        self.count = 0
        self.changed = asyncio.Event()


channels: dict[str, Subscribers] = {}


def notify(run_id):
    channel = channels.get(run_id)
    if channel:
        channel.changed.set()
        channel.changed = asyncio.Event()


async def events(task_id, run_id, cursor, still_allowed=None):
    from app.core.research.runs import TERMINAL, expire

    channel = channels.setdefault(run_id, Subscribers())
    channel.count += 1
    try:
        while True:
            changed = channel.changed
            if still_allowed and not await still_allowed():
                yield {"event": "error", "data": store.dump({"runId": run_id, "taskId": task_id,
                       "message": "会话或操作权限已变更，请重新登录并刷新。", "code": 403})}
                return
            # Read status and page in one snapshot, with no transaction held across yields.
            async with store.session_factory.begin() as session:
                rows = (await session.execute(text("""
                    SELECT r.status,r.heartbeat < now() - interval '90 seconds' AS stale,
                           e.id,e.event,e.payload FROM research_runs r
                    LEFT JOIN LATERAL (SELECT id,event,payload FROM research_run_events
                        WHERE run_id=r.id AND id>:cursor ORDER BY id LIMIT 100) e ON true
                    WHERE r.id=:id AND r.task_id=:task ORDER BY e.id
                """), {"id": run_id, "task": task_id, "cursor": cursor})).mappings().all()
                if rows and rows[0]["stale"] and rows[0]["status"] not in TERMINAL:
                    try:
                        await expire(session, task_id)
                    except ApiError as exc:
                        yield {"event": "error", "data": store.dump({"runId": run_id, "taskId": task_id,
                               "message": exc.message, "code": exc.status})}
                        return
                    continue
            for row in rows:
                if row["id"] is not None:
                    cursor = row["id"]
                    yield {"id": str(cursor), "event": row["event"], "data": store.dump(row["payload"])}
                if row["event"] in TERMINAL:
                    return
            if not rows or (rows[-1]["status"] in TERMINAL and len(rows) < 100):
                return
            if len(rows) < 100:
                try:
                    await asyncio.wait_for(changed.wait(), timeout=3.0)
                except TimeoutError:
                    pass  # Catch events from another API process and revalidate the session.
    finally:
        channel.count -= 1
        if channel.count == 0:
            channels.pop(run_id, None)