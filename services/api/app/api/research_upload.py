"""Bound multipart input before parsing a source export in a worker thread."""

from fastapi import APIRouter, Request
from pydantic import HttpUrl, TypeAdapter
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.api.research import reader, writer
from app.core.research import store as store
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin
from app.core.research.evidence import ingest, require_stage
from app.core.research.imports import MAX_FILE, parse_buyin_file
from app.core.research.rankings import batch_metric, mark_received

router = APIRouter(prefix="/research", tags=["research imports"], dependencies=[reader])


@router.post("/{task_id}/import/buyin/file")
async def import_buyin_file(task_id: str, request: Request, user: CurrentUser = writer):
    check_origin(request)
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise ApiError(415, "请上传 CSV 或 XLSX 文件。")

    async def bounded():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_FILE + 32_768:
                raise ApiError(413, "上传文件最大为 6 MiB。")
            yield chunk

    try:
        form = await MultiPartParser(request.headers, bounded(), max_files=1, max_fields=4, max_part_size=4096).parse()
    except MultiPartException as exc:
        raise ApiError(400, "请上传一个文件，并提供百应来源网址及当前任务版本。") from exc
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise ApiError(400, "缺少导出文件 file。")
        try:
            source = str(TypeAdapter(HttpUrl).validate_python(form.get("sourceUrl")))
            declared = form.get("confirmedProductUrl")
            if isinstance(declared, str) and not declared.strip():
                declared = None
            if declared is not None:
                declared = str(TypeAdapter(HttpUrl).validate_python(declared))
            revision = int(form.get("revision", ""))
            if revision < 1:
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "请提供有效的百应来源网址和当前任务版本。") from exc
        ranking = form.get("rankingMetric")
        if ranking not in (None, "", "gmv", "settlement"):
            raise ApiError(400, "请选择有效的报告排序指标。")
        task = await store.read(task_id, revision)
        require_stage(task, "buyin")
        rows = await run_in_threadpool(parse_buyin_file, upload.filename, await upload.read(MAX_FILE + 1))
    finally:
        await form.close()
    report = {"sourceUrl": source, "productUrl": declared, "rows": rows}
    metric = batch_metric(report)
    if ranking and ranking != metric:
        raise ApiError(400, "报告的排序指标与当前榜单不符，请切换到对应榜单后导入。")
    ingest(task, "buyin", report, allow_compass_export=True)
    task["lastImport"].update(method="file", actor=user.name, observedAt=store.timestamp())
    mark_received(task,task["sourceReports"].setdefault("buyin",{}),task["lastImport"]["observedAt"])
    if declared:
        task["lastImport"]["confirmedProductUrl"] = declared
    from app.core.research.runs import resume_after_input
    return await resume_after_input(await store.save(task),user,changed="buyin")