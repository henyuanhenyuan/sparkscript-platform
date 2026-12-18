"""Persist complete spoken transcripts and authorize access to their timed video slices."""
import asyncio
import json
import os
import tempfile
from pathlib import Path

import av
from filelock import FileLock
from sqlalchemy import text

from app.core.config import settings
from app.core.errors import ApiError
from app.core.research.evidence import video_key
from app.core.research.rankings import analysis_videos
from app.core.speech_alignment import align, extract_frames
from app.core.speech_media import VIDEO_ID, save_video, video_urls

MODEL = "sensevoice-int8"
ASR_SLOTS = asyncio.Semaphore(2)
ROOT = Path(__file__).resolve().parents[5]


def _resolve_dir(raw: str) -> Path:
    path = Path(raw)
    if path.is_absolute():
        return path.resolve()
    cwd_candidate = path.resolve()
    if cwd_candidate.exists():
        return cwd_candidate
    return (ROOT / path).resolve()


def ranked_needing_speech(task):
    return [row for row in analysis_videos(task) if not str(row.get("transcript") or "").strip()
            and (row.get("speech") or {}).get("status") != "no_speech"]


def _directory(asset_id):
    if not VIDEO_ID.fullmatch(asset_id):
        raise ApiError(404,"找不到这个抖音切片。")
    return _resolve_dir(settings.speech_store_dir) / asset_id


def _published(folder):
    record = folder/"manifest.json"
    if record.is_file() and (folder/"video.mp4").is_file():
        return json.loads(record.read_text(encoding="utf-8"))
    return None


def publish(asset_id, urls, model_dir):
    folder=_directory(asset_id)
    folder.mkdir(parents=True,exist_ok=True)
    with FileLock(str(folder/".process.lock"),timeout=150):
        if record:=_published(folder):
            return record
        with tempfile.TemporaryDirectory(prefix="capture-",dir=folder) as job:
            temp=Path(job)
            media=temp/"video.mp4"
            save_video(urls,media)
            intervals=align(media,model_dir)
            slices=[{"index":i,"text":text,"startMs":round(start*1000),"endMs":round(end*1000),"hasFrame":False}
                    for i,(text,start,end) in enumerate(intervals,1)]
            extract_frames(media,temp,slices)
            record={"assetId":asset_id,"model":MODEL,"status":"ready" if slices else "no_speech","slices":slices}
            (temp/"manifest.json").write_text(json.dumps(record,ensure_ascii=False),encoding="utf-8")
            for file in temp.iterdir():
                if file.name!="manifest.json":
                    os.replace(file,folder/file.name)
            os.replace(temp/"manifest.json",folder/"manifest.json")
    return record


async def _extract(row):
    url=row.get("url")
    asset_id=video_key(url) if url else ""
    if not VIDEO_ID.fullmatch(asset_id):
        raise ApiError(422,"这条榜单作品的抖音链接尚待核实。")
    if record:=await asyncio.to_thread(_published,_directory(asset_id)):
        return record
    model_dir=_resolve_dir(settings.speech_model_dir)
    if not all((model_dir/name).is_file() for name in ("model.int8.onnx","tokens.txt","silero_vad.onnx")):
        raise ApiError(503,"本机口播转写模型尚未就绪。")
    urls=await video_urls(asset_id)
    async with ASR_SLOTS:
        return await asyncio.to_thread(publish,asset_id,urls,model_dir)


def _attach_speech(row, record):
    row["speech"] = record
    if record["slices"] and not (row.get("transcript") or "").strip():
        row["transcript"] = "\n".join(line["text"] for line in record["slices"])


def blocking_reason(task):
    rows = analysis_videos(task)
    missing = ranked_needing_speech(task)
    links = sum(not row.get("url") for row in missing)
    if links:
        reason = f"还有 {links} 条百应作品缺少已核实的抖音链接，尚不能提取口播。"
    else:
        reason = f"口播原文已取得 {len(rows) - len(missing)}/{len(rows)} 条，仍有 {len(missing)} 条未完成。"
    errors = list(dict.fromkeys((row.get("speech") or {}).get("message", "") for row in missing))
    return reason + (" " + next((message for message in errors if message), "请保持本商品百应榜单打开后重试。"))


async def prepare(task, stage, progress=None, *, actor_id=None):
    if stage=="analysis":
        rows=analysis_videos(task)
    elif stage=="buyin":
        rows=[*task.get("settlement",[]),*task.get("buyin",[])]
    else:
        accepted=set(task.get("acceptedIds") or [])
        rows=[row for row in task["benchmarks"] if not accepted or row["id"] in accepted]
    link_error = None
    if actor_id and stage in {"analysis", "buyin"} and any(not row.get("url") for row in rows):
        from app.core import buyin_work_links
        try:
            await buyin_work_links.resolve(task, actor_id, progress)
        except (ApiError, OSError, RuntimeError, ValueError) as exc:
            link_error = exc.message if isinstance(exc, ApiError) else "暂时无法核实原榜作品链接，请保持百应榜单打开后重试。"
    pending=[row for row in rows if (row.get("speech") or {}).get("status") not in ("ready","no_speech")]
    if not rows:
        raise ApiError(409,"当前还没有可提取口播的抖音作品。")
    if progress:
        await progress("speech.start",{"total":len(pending)})
    works = [*task.get("buyin", []), *task.get("settlement", [])]
    by_id = {}
    for work in works:
        if work.get("url"):
            by_id.setdefault(video_key(work["url"]), []).append(work)
    succeeded = failed = silent = 0
    for completed,row in enumerate(pending,1):
        try:
            if not row.get("url"):
                raise ApiError(422, link_error or "这条榜单作品的抖音链接尚待核实，请保持本商品百应榜单打开后重试。")
            record=await _extract(row)
            _attach_speech(row, record)
            if stage in {"analysis","buyin"}:
                for other in by_id.get(record["assetId"], []):
                    if other is not row:
                        _attach_speech(other, record)
        except (ApiError,OSError,RuntimeError,ValueError,ImportError,av.error.FFmpegError) as exc:
            status=exc.message if isinstance(exc,ApiError) else "暂未取得这条作品的完整口播，可重试。"
            row["speech"]={"status":"error","message":status,"slices":[]}
        row["speechQuality"] = speech_quality(row)
        if row["speech"]["status"] == "no_speech":
            silent += 1
        elif row["speech"]["status"] == "ready" and str(row.get("transcript") or "").strip():
            succeeded += 1
        else:
            failed += 1
        if progress:
            await progress("speech.video",{"completed":completed,"total":len(pending),"videoId":row["id"],
                                            "status":row["speech"]["status"], "succeeded":succeeded,"failed":failed,"silent":silent})
    return rows


def speech_quality(row):
    speech = row.get("speech") or {}
    slices = [item for item in speech.get("slices") or [] if isinstance(item, dict)]
    text = str(row.get("transcript") or speech.get("text") or "").strip()
    frames = sum(1 for item in slices if item.get("hasFrame"))
    return {"status": speech.get("status"), "chars": len(text), "slices": len(slices),
            "frames": frames, "frameCoverage": round(frames / len(slices), 3) if slices else 0,
            "thin": speech.get("status") == "ready" and len(text) < 20}


async def asset(task_id, video_id, index=None):
    from app.core.research import store as store

    missing = ApiError(404, "这段视频或对应截图尚未取得。")
    if index is not None and not 1 <= index <= 2**31 - 1:
        raise missing
    async with store.session_factory() as session:
        rows = (await session.execute(text("""
            SELECT work->>'url', work#>>'{speech,assetId}'
            FROM product_research r CROSS JOIN LATERAL jsonb_array_elements(
                coalesce(r.payload->'settlement', '[]') || coalesce(r.payload->'buyin', '[]')
                || coalesce(r.payload#>'{settlementAnalysis,videos}', '[]')
                || coalesce(r.payload->'benchmarks', '[]')
                || coalesce(r.payload#>'{discovery,sample}', '[]')
            ) AS item(work)
            WHERE r.id=:id AND work->>'id'=:video_id
              AND work#>>'{speech,status}' IN ('ready', 'no_speech')
              AND (CAST(:frame AS int) IS NULL OR (work#>'{speech,slices}') @> jsonb_build_array(
                  jsonb_build_object('index', CAST(:frame AS int), 'hasFrame', true)))
        """), {"id": task_id, "video_id": video_id, "frame": index})).all()
        if index is not None and not rows:
            # Adopted scripts keep their source frames even after the research task is purged.
            rows = (await session.execute(text("""
                SELECT e->>'sourceVideoUrl', '' AS asset_id
                FROM scripts s CROSS JOIN LATERAL jsonb_array_elements(s.segments::jsonb) AS item(e)
                WHERE e->>'sourceFrameUrl' = :frame_url
                LIMIT 1
            """), {"frame_url": f"/api/research/{task_id}/speech/{video_id}/frames/{index}"})).all()
    for url, asset_id in rows:
        asset_id = asset_id or (video_key(url) if url else "")
        if url and asset_id == video_key(url) and VIDEO_ID.fullmatch(asset_id):
            file = _directory(asset_id) / ("video.mp4" if index is None else f"{index}.jpg")
            if file.is_file():
                return file
    raise missing