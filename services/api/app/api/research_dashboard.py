"""Cohort metrics for the BI homepage. SQL returns counts without loading video payloads."""
from datetime import datetime, time, timedelta
from enum import IntEnum

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.core import auth
from app.core.db import session_factory
from app.core.research.evidence import CHINA, FORMATS
from app.core.research.stages import ResearchProgress

router = APIRouter(tags=["research dashboard"])


class Days(IntEnum):
    week = 7
    month = 30
    quarter = 90


@router.get("/research-dashboard", dependencies=[Depends(auth.require_permission("task.read"))])
async def dashboard(days: Days = Days.month):
    today = datetime.now(CHINA).date()
    first = today - timedelta(days=int(days) - 1)
    params = {"start": datetime.combine(first, time.min, CHINA),
              "end": datetime.combine(today + timedelta(days=1), time.min, CHINA)}
    statement = text("""
        WITH cohort AS MATERIALIZED (
            SELECT id, created_at, updated_at, overview->'progress' AS progress,
                   overview#>>'{task,productName}' AS name, overview#>>'{task,productUrl}' AS url,
                   (overview#>>'{metrics,videos}')::int AS videos,
                   overview#>'{metrics,formats}' AS formats,
                   (overview#>>'{metrics,highLikes}')::bigint AS high_likes,
                   (overview#>>'{metrics,sampled}')::bigint AS sampled,
                   (overview#>>'{metrics,accepted}')::int AS accepted,
                   (overview#>>'{metrics,reviewed}')::boolean AS reviewed
            FROM product_research
            WHERE overview IS NOT NULL AND created_at>=:start AND created_at<:end
        ), scripts_in_period AS (
            SELECT (s.created_at::timestamptz AT TIME ZONE 'Asia/Shanghai')::date AS day
            FROM cohort c JOIN research_script_links l ON c.id=l.task_id JOIN scripts s ON s.id=l.script_id
            WHERE s.created_at::timestamptz>=:start AND s.created_at::timestamptz<:end
        ), daily AS (
            SELECT (created_at AT TIME ZONE 'Asia/Shanghai')::date AS day, 1 AS tasks, 0 AS scripts FROM cohort
            UNION ALL SELECT day, 0, 1 FROM scripts_in_period
        )
        SELECT jsonb_build_object(
          'totals', (SELECT jsonb_build_object('tasks',count(*),'videos',coalesce(sum(videos),0),
            'highLikes',coalesce(sum(high_likes),0),'sampled',coalesce(sum(sampled),0),
            'accepted',coalesce(sum(accepted),0),
            'reviewed',count(*) FILTER (WHERE reviewed),'scripts',(SELECT count(*) FROM scripts_in_period)) FROM cohort),
          'formats', (SELECT jsonb_object_agg(key,value) FROM (
              SELECT e.key,sum(e.value::int) AS value FROM cohort c CROSS JOIN LATERAL
              jsonb_each_text(c.formats) e GROUP BY e.key) f),
          'stageCounts', (SELECT jsonb_agg(jsonb_build_object('progress',progress,'n',n))
                          FROM (SELECT progress,count(*) n FROM cohort GROUP BY progress) g),
          'daily', (SELECT jsonb_object_agg(day,jsonb_build_object('tasks',tasks,'scripts',scripts)) FROM (
              SELECT day,sum(tasks) AS tasks,sum(scripts) AS scripts FROM daily GROUP BY day) d),
          'recent', (SELECT jsonb_agg(jsonb_build_object('id',id,'productName',name,'productUrl',url,'progress',progress,
              'flow',overview->'task'->'flow',
              'updatedAt',updated_at) ORDER BY updated_at DESC,id) FROM
              (SELECT cohort.*, product_research.overview AS overview FROM cohort
               JOIN product_research ON product_research.id=cohort.id
               ORDER BY updated_at DESC,id LIMIT 8) r)
        )
    """)
    async with session_factory() as session:
        report = (await session.execute(statement, params)).scalar_one()
    daily = report.pop("daily") or {}
    stages = {}
    for group in report.pop("stageCounts") or []:
        step = ResearchProgress(**group["progress"]).step()
        stages[step] = stages.get(step, 0) + group["n"]
    recent = report["recent"] or []
    for task in recent:
        task["step"] = ResearchProgress(**task.pop("progress")).step()
        task["flow"] = task.get("flow") or {}
    report.update(days=int(days), to=today.isoformat(), formats={**dict.fromkeys(FORMATS, 0), **(report["formats"] or {})},
                  stages=stages, recent=recent)
    report["from"] = first.isoformat()
    report["trend"] = [{"date": date, **daily.get(date, {"tasks": 0, "scripts": 0})}
                       for date in ((first + timedelta(days=i)).isoformat() for i in range(days))]
    return report