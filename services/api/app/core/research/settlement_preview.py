"""Preview the selling points of an authorized settlement board using saved originals."""

from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
from urllib.parse import urlsplit

from app.core.research import analysis as research_analysis, store as store
from app.core.errors import ApiError
from app.core.research.evidence import CHINA, douyin_video_url, ingest, on_domain, product_key, refresh_query, require_stage, video_key
from app.core.research.policy import settlement_preview_allowed

MIN_SAMPLES = 3
MAX_SAMPLES = 4
PERIOD_FIELDS = ("periodStart", "periodEnd", "periodLabel", "observedOn")


def _target(task):
    from app.core.research.product_identity import product_url
    return product_key(product_url(task))


def _samples(task):
    rows = task.get("settlement") or []
    target = _target(task)
    if not rows or not target.startswith("douyin-product:"):
        return []
    scopes = {(row.get("sourceUrl"), *(row.get(key) for key in PERIOD_FIELDS)) for row in rows}
    snapshots = {row["sourceSnapshotId"] for row in rows if row.get("sourceSnapshotId")}
    source = rows[0].get("sourceUrl") or ""
    if (len(scopes) != 1 or len(snapshots) > 1 or urlsplit(source).scheme != "https"
            or not on_domain(source, "buyin.jinritemai.com")):
        return []
    if any(row.get("rankingMetric") != "settlement" or product_key(row.get("productUrl") or "") != target
           or not isinstance(row.get("settlementRank"), int) for row in rows):
        return []

    saved_originals = {video_key(row["url"]): row for row in (task.get("discovery") or {}).get("sample", [])
                       if row.get("url") and (row.get("transcript") or "").strip()}
    result, works, originals = [], set(), set()
    for row in sorted(rows, key=lambda video: video["settlementRank"]):
        url = row.get("url")
        if not url or not douyin_video_url(url) or not 1 <= row["settlementRank"] <= 10:
            continue
        work = video_key(url)
        original = row if (row.get("transcript") or "").strip() else saved_originals.get(work, {})
        text = (original.get("transcript") or "").strip()
        key = "".join(text.split())
        if not key or work in works or key in originals:
            continue
        sample = {**row, "transcript": original["transcript"]}
        if original.get("speech"):
            sample["speech"] = original["speech"]
        result.append(sample)
        works.add(work)
        originals.add(key)
        if len(result) == MAX_SAMPLES:
            break
    return result


def _fingerprint(task, videos):
    evidence = [[v.get(key) for key in ("id", "url", "sourceUrl", "sourceSnapshotId", "settlementRank",
                                       *PERIOD_FIELDS, "transcript", "speech")] for v in videos]
    return sha256(store.dump([_target(task), task.get("category"), evidence]).encode()).hexdigest()


def _completed(task, videos):
    previous = task.get("settlementPreview") or {}
    if (len(videos) >= MIN_SAMPLES and previous.get("points")
            and previous.get("fingerprint") == _fingerprint(task, videos)):
        return previous
    return None


def overview(task):
    videos = _samples(task)
    rows = task.get("settlement") or []
    first = rows[0] if rows else {}
    ready = len(videos) >= MIN_SAMPLES
    completed = _completed(task, videos)
    return {
        "status": "ready" if completed else "available" if ready else "waiting",
        "boardCount": len(rows),
        "samples": [{key: video[key] for key in ("id", "url", "title", "author", "settlementRank") if key in video}
                    for video in videos],
        **{key: first[key] for key in ("sourceUrl", *PERIOD_FIELDS) if first.get(key)},
        "points": completed["points"] if completed else [],
        **({"generatedAt": completed["generatedAt"]} if completed else {}),
    }


def adopt(task, user):
    """Carry the verified preview forward and pin the exact originals used for it."""
    if not settlement_preview_allowed(task) or task["step"] != "buyin":
        return False
    videos = _samples(task)
    completed = _completed(task, videos)
    if not completed:
        return False
    first = videos[0]
    task["settlementAnalysis"] = {
        "videos": deepcopy(videos), "sourceUrl": first["sourceUrl"],
        **{key: first[key] for key in PERIOD_FIELDS if first.get(key)},
        "adoptedAt": store.timestamp(), "adoptedBy": user.name,
    }
    task["points"] = deepcopy(completed["points"])
    refresh_query(task)
    return True


async def analyze(task, user):
    require_stage(task, "buyin")
    if not settlement_preview_allowed(task):
        raise ApiError(409, "当前任务可在原有卖点分析步骤使用结算榜。")
    videos = _samples(task)
    if len(videos) < MIN_SAMPLES:
        raise ApiError(409, "同商品结算榜至少需要 3 条不同作品的链接和原文。")
    if _completed(task, videos):
        return store.public(task)
    points = await research_analysis.analyze_preview_points(task, videos)
    task["settlementPreview"] = {"fingerprint": _fingerprint(task, videos), "points": points,
                                 "generatedAt": store.timestamp(), "generatedBy": user.name}
    return await store.save(task)


async def import_report(task, report, user):
    try:
        dates = {date.fromisoformat(row.get("observedOn") or row["periodEnd"]) for row in report["rows"]}
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(400, "结算预研需要官方观察日期，或近30天统计起止日期。") from exc
    if len(dates) != 1 or max(dates) > datetime.now(CHINA).date():
        raise ApiError(400, "请导入同一次观察的结算榜，观察日期不能晚于今天。")

    # Normalize with the same rules as a settlement import, then transfer only its board.
    # A preview never updates the active GMV import or wakes its reader.
    normalized = deepcopy(task)
    ingest(normalized, "buyin", report, observed_on=dates.pop())
    if task.get("settlement") != normalized["settlement"]:
        task["settlement"] = normalized["settlement"]
        task = await store.persist(task)
    result = store.public(task)
    preview = result.get("settlementPreview")
    if not isinstance(preview, dict) or preview.get("status") != "available":
        return result
    try:
        return await analyze(task, user)
    except ApiError as exc:
        if exc.status == 409:
            result = store.public(await store.read(task["id"]))
        preview = result.get("settlementPreview")
        if isinstance(preview, dict) and preview.get("status") != "ready":
            preview["error"] = "榜单已保存。" + exc.message
        return result