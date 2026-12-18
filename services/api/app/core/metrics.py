import asyncio
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.core.config import settings
from app.core.db import session_factory

# China has no daylight saving time, so a fixed offset matches Asia/Shanghai.
BEIJING = timezone(timedelta(hours=8))
TREND_DAYS = 14
SCRIPT_STATUSES = ["needs_work", "in_review", "revision_ready", "approved", "rejected"]
FEEDBACK_STATUSES = ["draft", "submitted", "resolved"]
REVIEW_STATUSES = ["pending", "completed"]
QUEUE_STATUSES = ["queued", "running", "failed", "idle"]
HOOK_STATUSES = ["pending", "ready", "archived"]


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _filled(rows: list[tuple[str, int]], keys: list[str]) -> dict[str, int]:
    counts = {key: 0 for key in keys}
    for status, count in rows:
        counts[str(status)] = int(count)
    return counts


async def _by_day(session, sql: str, since: datetime) -> dict[str, int]:
    rows = (await session.execute(text(sql), {"since": since})).all()
    return {str(day): int(count) for day, count in rows}


_GROUP_SQL = """
    SELECT 'scripts' AS kind, status::text AS key, count(*) AS total FROM scripts GROUP BY status
    UNION ALL
    SELECT 'feedback', status::text, count(*) FROM feedback GROUP BY status
    UNION ALL
    SELECT 'reviews', status::text, count(*) FROM reviews GROUP BY status
    UNION ALL
    SELECT 'rewrite_jobs', status::text, count(*) FROM rewrite_jobs GROUP BY status
    UNION ALL
    SELECT 'hooks', status::text, count(*) FROM hooks GROUP BY status
"""

_SUBMITTED_SQL = """
    SELECT to_char((created_at::timestamptz AT TIME ZONE 'Asia/Shanghai')::date, 'YYYY-MM-DD') AS day,
           count(*)
    FROM feedback
    WHERE created_at::timestamptz >= :since
    GROUP BY day
"""

_RESOLVED_SQL = """
    SELECT to_char((updated_at::timestamptz AT TIME ZONE 'Asia/Shanghai')::date, 'YYYY-MM-DD') AS day,
           count(*)
    FROM feedback
    WHERE status = 'resolved' AND updated_at::timestamptz >= :since
    GROUP BY day
"""

_APPROVED_SQL = """
    SELECT to_char((confirmed_at::timestamptz AT TIME ZONE 'Asia/Shanghai')::date, 'YYYY-MM-DD') AS day,
           count(*)
    FROM script_confirmations
    WHERE confirmed_at::timestamptz >= :since
    GROUP BY day
"""


async def _run(fn):
    async with session_factory() as session:
        return await fn(session)


async def _grouped(session):
    rows = (await session.execute(text(_GROUP_SQL))).all()
    groups: dict[str, list[tuple[str, int]]] = {
        "scripts": [], "feedback": [], "reviews": [], "rewrite_jobs": [], "hooks": []
    }
    for kind, key, total in rows:
        groups[str(kind)].append((str(key), int(total)))
    return groups


async def _extras(session):
    stages_rows = (
        await session.execute(
            text(
                """
                SELECT COALESCE(payload::json ->> 'stage', 'unknown') AS stage, count(*)
                FROM product_tasks
                GROUP BY stage
                """
            )
        )
    ).all()
    rules = (await session.execute(text("SELECT count(*) FROM rules"))).scalar_one()
    seen = (
        await session.execute(
            text("SELECT value FROM app_meta WHERE key = 'rewrite_worker_seen'")
        )
    ).scalar_one_or_none()
    return {str(stage): int(count) for stage, count in stages_rows}, rules, seen


async def collect_metrics() -> dict[str, object]:
    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    today = now.astimezone(BEIJING).date()
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(TREND_DAYS - 1, -1, -1)]
    since = datetime.combine(today - timedelta(days=TREND_DAYS - 1), datetime.min.time(), tzinfo=BEIJING)

    groups, (stages, rules, seen), submitted, resolved, approved = await asyncio.gather(
        _run(_grouped),
        _run(_extras),
        _run(lambda session: _by_day(session, _SUBMITTED_SQL, since)),
        _run(lambda session: _by_day(session, _RESOLVED_SQL, since)),
        _run(lambda session: _by_day(session, _APPROVED_SQL, since)),
    )
    scripts = _filled(groups["scripts"], SCRIPT_STATUSES)
    feedback = _filled(groups["feedback"], FEEDBACK_STATUSES)
    reviews = _filled(groups["reviews"], REVIEW_STATUSES)
    queue = _filled(groups["rewrite_jobs"], QUEUE_STATUSES)
    hooks = _filled(groups["hooks"], HOOK_STATUSES)
    online = bool(seen) and int(seen) > now_ms - 90_000

    trend = [
        {
            "date": day,
            "submitted": submitted.get(day, 0),
            "resolved": resolved.get(day, 0),
            "approved": approved.get(day, 0),
        }
        for day in days
    ]

    return {
        "generatedAt": timestamp(),
        "scripts": {"total": sum(scripts.values()), "byStatus": scripts},
        "feedback": {"total": sum(feedback.values()), "byStatus": feedback},
        "reviews": {"total": sum(reviews.values()), "byStatus": reviews},
        "queue": {
            "enabled": bool(settings.rewrite_worker_token),
            "online": online,
            "total": sum(queue.values()),
            "byStatus": queue,
        },
        "tasks": {"total": sum(stages.values()), "byStage": stages},
        "hooks": {"total": sum(hooks.values()), "byStatus": hooks},
        "rules": {"total": int(rules)},
        "trend": trend,
    }


_CACHE_SECONDS = 2.0
_cache: tuple[float, dict[str, object]] | None = None
_cache_lock = asyncio.Lock()


async def collect_metrics_cached() -> dict[str, object]:
    """Share one snapshot across dashboard polls and SSE clients for a couple of seconds."""
    global _cache
    cached = _cache
    if cached and time.monotonic() - cached[0] < _CACHE_SECONDS:
        return cached[1]
    async with _cache_lock:
        cached = _cache
        if cached and time.monotonic() - cached[0] < _CACHE_SECONDS:
            return cached[1]
        data = await collect_metrics()
        _cache = (time.monotonic(), data)
        return data


def snapshot_fingerprint(metrics: dict[str, object]) -> str:
    payload = {key: value for key, value in metrics.items() if key != "generatedAt"}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
