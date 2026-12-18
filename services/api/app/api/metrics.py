import asyncio
import json

from fastapi import APIRouter, Depends, Request
from sse_starlette.sse import EventSourceResponse

from app.core import auth, rbac
from app.core.auth import CurrentUser
from app.core.metrics import collect_metrics_cached, snapshot_fingerprint

router = APIRouter(tags=["metrics"])
require_metrics = auth.require_permission("metrics.read")

POLL_SECONDS = 3


@router.get("/metrics")
async def metrics(_: CurrentUser = Depends(require_metrics)) -> dict:
    return await collect_metrics_cached()


@router.get("/events")
async def events(request: Request, actor: CurrentUser = Depends(require_metrics)) -> EventSourceResponse:
    async def stream():
        previous: str | None = None
        first = True
        while not await request.is_disconnected():
            current = await auth.current_user(request)
            if current is None or current.id != actor.id or not await rbac.allowed(actor.id, "metrics.read"):
                return
            try:
                snapshot = await collect_metrics_cached()
            except Exception:
                await asyncio.sleep(POLL_SECONDS)
                continue
            fingerprint = snapshot_fingerprint(snapshot)
            if fingerprint != previous:
                previous = fingerprint
                yield {
                    "event": "snapshot" if first else "metrics",
                    "data": json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
                }
                first = False
            await asyncio.sleep(POLL_SECONDS)

    return EventSourceResponse(stream(), ping=15, send_timeout=20)
