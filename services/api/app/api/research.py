"""Product research HTTP entry points. Mutations use the existing session and RBAC."""

import logging
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    ValidationError,
    field_validator,
)

from app.core import auth
from app.core.research import settlement_preview as settlement_preview
from app.core.research import store as store
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.research.evidence import (
    CHINA,
    FORMATS,
    clear_benchmarks,
    excluded_benchmark,
    ingest,
    missing_criteria,
    product_key,
    refresh_query,
    require_stage,
    select_benchmarks,
    video_key,
)
from app.core.research.operations import execute
from app.core.scripts.standard_scripts import (
    get_standard_frame,
    get_standard_script,
    get_standard_template,
    list_standard_scripts,
)

log = logging.getLogger(__name__)
Stage = Literal["discovery", "buyin", "benchmarks"]
reader = Depends(auth.require_permission("task.read"))
router = APIRouter(prefix="/research", tags=["research"], dependencies=[reader])
writer = Depends(auth.require_permission("task.write"))
judge = Depends(auth.require_permission("task.judge"))
author = Depends(auth.require_permission("script.create"))
Revision = Annotated[int, Field(gt=0)]


@router.get("/{task_id}/speech/{video_id}/video")
async def spoken_work(task_id: str, video_id: str):
    from app.core.research.speech import asset
    return FileResponse(await asset(task_id, video_id), media_type="video/mp4",
                        headers={"Cache-Control":"private, no-store"})


@router.get("/{task_id}/speech/{video_id}/frames/{index}")
async def spoken_frame(task_id: str, video_id: str, index: int):
    from app.core.research.speech import asset
    return FileResponse(await asset(task_id, video_id, index), media_type="image/jpeg",
                        headers={"Cache-Control":"private, no-store"})


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Revision | None = None


class CollectOptions(Version):
    rankingMetric: Literal["gmv","settlement"] | None = None


class Create(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    productUrl: HttpUrl | None = None
    productName: str = Field("", max_length=160)
    category: str = Field("", max_length=100)
    candidateCount: int = Field(10, ge=1, le=100)
    sampleSize: int = Field(20, ge=2, le=200, multiple_of=2)
    requestId: UUID | None = None

    @field_validator("productUrl", mode="before")
    @classmethod
    def optional_url(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class ProductEdit(Version):
    productUrl: HttpUrl | None = None
    productName: str | None = Field(None, max_length=160)
    category: str | None = Field(None, max_length=100)
    searchTerms: list[Annotated[str, Field(min_length=1, max_length=60)]] | None = Field(None, max_length=4)
    buyinPromotion: str | None = Field(None, max_length=2000)
    manualSku: str | None = Field(None, max_length=32)

    @field_validator("productName", "category", "buyinPromotion", "manualSku")
    @classmethod
    def nonblank(cls, value):
        return value.strip() if value else None


class Batch(Version):
    sourceUrl: HttpUrl
    productLinksOnly: bool = False
    rankingMetric: Literal["gmv","settlement"] | None = None
    productUrl: HttpUrl | None = None
    query: str | None = Field(None, max_length=600)
    rows: list[dict] = Field(min_length=1, max_length=2000)

    @field_validator("productUrl", mode="before")
    @classmethod
    def optional_product_url(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class Review(Version):
    acceptedIds: list[str] = Field(min_length=1, max_length=100)
    verificationNotes: dict[str, Annotated[str, Field(max_length=600)]] = Field(default_factory=dict, max_length=100)
    useAvailable: bool = False


class RejectBenchmarkRound(Version):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: Revision
    reason: str = Field(min_length=1, max_length=600)
    searchQueries: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=1, max_length=10)


class DiscoveryFormat(Version):
    revision: Revision
    videoUrl: HttpUrl
    format: str = Field(min_length=1, max_length=20)


@router.patch("/{task_id}/discovery/format")
async def confirm_discovery_format(task_id: str, args: DiscoveryFormat, request: Request, user: CurrentUser = writer):
    from app.core.research.similarity import annotate_discovery

    check_origin(request)
    if args.format not in FORMATS:
        raise ApiError(400, "请选择四种视频形式之一。")
    task = await store.read(task_id, args.revision)
    key = video_key(str(args.videoUrl))
    report = task.get("sourceReports", {}).get("discovery", {})
    lead = next((v for v in report.get("leads", []) if video_key(v["url"]) == key), None)
    if not lead or lead.get("format") in FORMATS:
        raise ApiError(409, "该作品已更新，请刷新本任务的待补证线索。")
    eligible, _ = await annotate_discovery(task, [{**lead, "format": args.format}], [])
    if not eligible:
        raise ApiError(409, "该作品还缺少商品关联、带货、日期或点赞证据，暂时不能入样。")
    ingest(task, "discovery", {"rows": eligible, "sourceUrl": lead["url"]})
    row = next(v for v in task["discoveryPool"] if v["id"] == key)
    row["formatReview"] = {"by": user.name, "at": store.timestamp(), "sourceUrl": lead["url"]}
    task["lastImport"].update(method="format_review", actor=user.name, observedAt=row["formatReview"]["at"])
    return await store.save(task)


class BenchmarkQuotes(Version):
    revision: Revision
    openingText: str = Field(min_length=1, max_length=12000)
    closingText: str = Field(min_length=1, max_length=12000)
    standardScriptId: str | None = Field(None, min_length=1, max_length=80)


async def body(request, schema, limit=65536):
    raw = await read_json(request, limit)
    try:
        return schema.model_validate(raw)
    except ValidationError as exc:
        error = exc.errors()[0]
        field = ".".join(map(str, error["loc"]))
        raise ApiError(400, f"请检查提交字段 {field}。") from exc


@router.get("")
async def list_tasks(_: CurrentUser = reader):
    return {"tasks": await store.listing()}


@router.post("", status_code=201)
async def create_task(request: Request, user: CurrentUser = writer):
    check_origin(request)
    args = await body(request, Create)
    if not args.productUrl and not args.productName:
        raise ApiError(400, "请输入商品名称或商品链接。")
    task = store.new_task(str(args.productUrl) if args.productUrl else "", args.productName, args.category,
                          args.candidateCount, args.sampleSize)
    task["inputIntent"] = {"action": "research", "inputType": "product_url" if args.productUrl else "product_name"}
    if args.requestId:
        return await store.create(task, request_id=args.requestId, actor_id=user.id)
    return await store.create(task)


@router.get("/standard-scripts")
async def standard_script_index(_: CurrentUser = reader):
    return {"scripts": list_standard_scripts()}


@router.get("/standard-scripts/{standard_id}")
async def standard_script(standard_id: str, _: CurrentUser = reader):
    script = get_standard_script(standard_id)
    if script is None:
        raise ApiError(404, "找不到这份标准稿。")
    return script


@router.get("/standard-scripts/{standard_id}/template.csv", response_class=FileResponse)
async def standard_template(standard_id: str, _: CurrentUser = reader):
    template = get_standard_template(standard_id)
    if template is None:
        raise ApiError(404, "找不到这份标准稿的套写模板。")
    path, filename = template
    return FileResponse(path, media_type="text/csv", filename=filename, headers={"Cache-Control": "private, no-store"})


@router.get("/standard-scripts/{standard_id}/frames/{filename}")
async def standard_frame(standard_id: str, filename: str, _: CurrentUser = reader):
    path = get_standard_frame(standard_id, filename)
    if path is None or not path.is_file():
        raise ApiError(404, "找不到这份标准稿的参考图。")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/{task_id}")
async def get_task(task_id: str, view: Literal["full", "compact"] = "full", _: CurrentUser = reader):
    return store.public(await store.read(task_id), include_report_details=view == "full")


@router.delete("/{task_id}", dependencies=[Depends(auth.require_permission("task.delete"))])
async def delete_task(task_id: str, revision: Revision, request: Request):
    check_origin(request)
    await store.delete(task_id, revision)
    return {"deleted": task_id}


@router.get("/{task_id}/source-report/{stage}")
async def get_source_report(task_id: str, stage: Stage, _: CurrentUser = reader):
    return await store.source_report(task_id, stage)


@router.get("/{task_id}/buyin-source")
async def get_buyin_source(task_id: str, rankingMetric: Literal["gmv","settlement"] | None = None,
                           user: CurrentUser = reader):
    from app.core.research.sources import buyin_sku, buyin_status
    product = await store.task_product(task_id)
    if rankingMetric:
        product["requestedRankingMetric"]=rankingMetric
    return {**await buyin_status(product, actor=user.id, workbench_session=getattr(user, "session_id", None)),
            "productId": buyin_sku(product)}


@router.patch("/{task_id}")
async def change_product(task_id: str, request: Request, user: CurrentUser = writer):
    check_origin(request)
    args = await body(request, ProductEdit)
    task = await store.read(task_id, args.revision)
    product_url = str(args.productUrl) if args.productUrl else ""
    if product_url and task["productUrl"] and product_url != task["productUrl"]:
        raise ApiError(409, "该研究已绑定商品链接，请新建研究以更换商品。")
    link_added = bool(product_url and not task["productUrl"])
    if link_added:
        if ((task.get("settlementAnalysis") or task.get("gmvCoverage")) and task.get("resolvedProductUrl")
                and product_key(product_url) != product_key(task["resolvedProductUrl"])):
            raise ApiError(409, "已有该商品的百应证据。请为另一个商品新建研究。")
        task["productUrl"] = product_url
        task.pop("resolvedProductUrl", None)
    source_changed = bool((args.category and args.category != task["category"]) or
                          (args.productName and args.productName != task["productName"]) or link_added)
    if args.category and args.category != task["category"]:
        task["category"] = args.category
        clear_benchmarks(task)
        refresh_query(task)
    if args.searchTerms is not None:
        before = task.get("searchQueries", [])
        search_terms = list(dict.fromkeys(term.strip() for term in args.searchTerms if term.strip()))
        if search_terms != task.get("searchTerms", []):
            task.pop("benchmarkSearchQueries", None)
        task["searchTerms"] = search_terms
        refresh_query(task)
        removed_terms = set(before) - set(task["searchQueries"])
        if removed_terms:
            task["benchmarks"] = [v for v in task["benchmarks"] if v.get("query") not in removed_terms]
            remaining = {v["id"] for v in task["benchmarks"]}
            select_benchmarks(task, [vid for vid in task["acceptedIds"] if vid in remaining])
    if args.manualSku is not None:
        from app.core.buyin_product_entry import promotion_page
        value = args.manualSku.strip()
        if not promotion_page(value):
            raise ApiError(400, "商品编号需要是纯数字（如 3836533106383388880）。")
        task["manualSku"] = value
    if args.buyinPromotion is not None:
        from app.core import buyin_native, buyin_product_entry
        value = args.buyinPromotion.strip()
        code = buyin_native.promotion_from_url(value) if value.startswith("http") else value
        if not code or not buyin_product_entry.promotion_page(code):
            raise ApiError(400, "请提供百应商品决策页地址或数字推广编号。")
        task["buyinPromotionId"] = code
    if args.productName and args.productName != task["productName"]:
        task["productName"] = args.productName
        task["scriptId"] = None
        task.pop("generation", None)
        task.pop("scriptResults", None)
    if source_changed:
        from app.core.research.similarity import refresh_product_matches
        await refresh_product_matches(task)
    from app.core.research.runs import resume_after_input
    return await resume_after_input(await store.save(task),user)


class TranscriptUpdate(Version):
    revision: Revision
    transcript: str = Field(min_length=1, max_length=240_000)


@router.patch("/{task_id}/videos/{video_id}/transcript")
async def update_video_transcript(task_id: str, video_id: str, request: Request, user: CurrentUser = writer):
    check_origin(request)
    args = await body(request, TranscriptUpdate, 1_500_000)
    task = await store.read(task_id, args.revision)
    matches = [
        v for v in [
            *(task.get("settlement") or []),
            *(task.get("buyin") or []),
            *((task.get("settlementAnalysis") or {}).get("videos") or []),
        ]
        if isinstance(v, dict) and v.get("id") == video_id
    ]
    if not matches:
        raise ApiError(404, "当前任务中没有这条商品视频。")
    transcript = args.transcript.strip()
    if not transcript:
        raise ApiError(422, "请填写这条视频的口播原文。")
    if all(transcript == (v.get("transcript") or "").strip() for v in matches):
        return store.public(task)
    now = store.timestamp()
    speech_record = {"status": "ready", "slices": [], "message": "人工补充口播原文"}
    quality = {"status": "ready", "chars": len(transcript), "slices": 0,
               "frames": 0, "frameCoverage": 0, "thin": len(transcript) < 20}
    for video in matches:
        video.update(transcript=transcript, transcriptBy=user.name, transcriptAt=now,
                     speech=dict(speech_record), speechQuality=dict(quality))
    # Existing points were derived from the previous transcript set; rebuild on
    # the next analysis instead of keeping stale evidence.
    task["points"] = []
    task.pop("benchmarkSearchQueries", None)
    return await store.save(task)


@router.patch("/{task_id}/benchmarks/{video_id}/transcript")
async def update_transcript(task_id: str, video_id: str, request: Request, user: CurrentUser = writer):
    check_origin(request)
    args = await body(request, TranscriptUpdate, 1_500_000)
    task = await store.read(task_id, args.revision)
    video = next((v for v in task["benchmarks"] if v["id"] == video_id), None)
    if video is None:
        raise ApiError(404, "当前任务中没有这条对标。")
    transcript = args.transcript.strip()
    if not transcript:
        raise ApiError(422, "请填写这条视频的口播原文。")
    if transcript == (video.get("transcript") or "").strip():
        return store.public(task)
    for field in ("openingText", "closingText", "quotesBy", "quotesAt"):
        video.pop(field, None)
    video.update(transcript=transcript, transcriptBy=user.name, transcriptAt=store.timestamp())
    if video_id in task["acceptedIds"]:
        select_benchmarks(task, [key for key in task["acceptedIds"] if key != video_id])
    return await store.save(task)


@router.post("/{task_id}/import/{stage}")
async def import_report(task_id: str, stage: Stage, request: Request, user: CurrentUser = writer):
    check_origin(request)
    batch = await body(request, Batch, 8_000_000)
    task = await store.read(task_id, batch.revision)
    report = batch.model_dump(mode="json")
    if batch.productLinksOnly:
        from app.core.benchmark_carts import attach_manual
        if stage!="benchmarks" or batch.revision is None:
            raise ApiError(400,"补商品链接仅适用于本期候选，需要提供当前任务版本。")
        if not attach_manual(task,report,user.name,store.timestamp()):
            return store.public(task)
        return await store.save(task)
    if stage=="benchmarks":
        from app.core.benchmark_carts import manual_cards
        manual_cards(report["rows"])
    if stage == "discovery":
        from app.core.research.evidence import merge_discovery_leads
        from app.core.research.similarity import annotate_discovery
        report["rows"], remaining = await annotate_discovery(task, report["rows"], [])
        if remaining:
            merged = merge_discovery_leads(task, remaining)
            task["sourceReports"].setdefault("discovery", {}).update(leads=merged, sourceUrl=str(batch.sourceUrl))
    ingest(task, stage, report)
    task["lastImport"].update(method="import", actor=user.name, observedAt=store.timestamp())
    if stage=="benchmarks":
        imported_ids={video_key(r["url"]) for r in report["rows"]}
        for row in task["benchmarks"]:
            if row["id"] in imported_ids:
                row["manualImport"]={"by":user.name,"at":task["lastImport"]["observedAt"]}
    if stage=="buyin":
        from app.core.research.rankings import mark_received
        mark_received(task,task["sourceReports"].setdefault("buyin",{}),task["lastImport"]["observedAt"])
    if stage == "discovery":
        task["sourceReports"].setdefault("discovery", {}).update(
            importedAt=task["lastImport"]["observedAt"], sourceUrl=str(batch.sourceUrl))
    from app.core.research.runs import resume_after_input
    return await resume_after_input(await store.save(task),user,changed=stage)


@router.post("/{task_id}/collect/{stage}")
async def collect_report(task_id: str, stage: Stage, request: Request,
                         args: CollectOptions | None = None, user: CurrentUser = writer):
    check_origin(request)
    from app.core.research.runs import resume_after_input
    if args and args.rankingMetric and stage!="buyin":
        raise ApiError(400,"仅百应采集可选择排行指标。")
    return await resume_after_input(await execute(task_id, stage, args.revision if args else None, user,
                                                 ranking_metric=args.rankingMetric if args else None),
                                    user, changed=stage)


@router.post("/{task_id}/analyze")
async def analyze(task_id: str, request: Request, args: Version | None = None, user: CurrentUser = writer):
    check_origin(request)
    from app.core.research.runs import resume_after_input
    return await resume_after_input(await execute(task_id, "analyze", args.revision if args else None, user),
                                    user, changed="analyze")


@router.post("/{task_id}/settlement-preview")
async def analyze_settlement_preview(task_id: str, request: Request, args: Version, user: CurrentUser = writer):
    check_origin(request)
    return await settlement_preview.analyze(await store.read(task_id, args.revision), user)


@router.post("/{task_id}/review")
async def review(task_id: str, request: Request, user: CurrentUser = judge):
    check_origin(request)
    args = await body(request, Review)
    task = await store.read(task_id, args.revision)
    require_stage(task, "benchmarks")
    accepted = set(args.acceptedIds)
    if not task["batchPresented"] and not (args.useAvailable and task["benchmarks"]):
        raise ApiError(409, "请先收集指定数量的当期对标，再提交人工筛选结果。")
    if len(accepted) != len(args.acceptedIds) or not accepted.issubset({v["id"] for v in task["benchmarks"]}):
        raise ApiError(400, "只能采用本任务当期队列中的视频，每条只能选择一次。")
    if not set(args.verificationNotes).issubset(accepted):
        raise ApiError(400, "核验依据只能关联到本次采用的视频。")
    now = store.timestamp()
    today = datetime.now(CHINA).date()
    existing = set(task["acceptedIds"])
    from app.core.benchmark_carts import selection_status
    for row in task["benchmarks"]:
        if row["id"] not in accepted or row["id"] in existing:
            continue
        if excluded_benchmark(row, today, row.get("benchmarkPublicationWindow")):
            raise ApiError(409, f"「{row['title']}」已不符合本期筛选条件，请移出并补位。")
        row["selectionReviewedAt"]=now
        if row.get("benchmarkCheck"):
            continue
        missing = missing_criteria(row)
        if selection_status(task, row) in ("missing", "different"):
            missing.append("抖音商品链接")
        if missing:
            note = args.verificationNotes.get(row["id"], "").strip()
            if not note:
                raise ApiError(409, f"请先核验「{row['title']}」的{'、'.join(dict.fromkeys(missing))}，并填写核验依据。")
            row["benchmarkCheck"] = {"by": user.name, "at": now, "note": note,
                                     "criteria": list(dict.fromkeys(missing))}
    if task["reviewed"] and accepted == existing:
        return store.public(task)
    select_benchmarks(task, args.acceptedIds)
    task.update(reviewed=True, reviewedBy=user.name, reviewedAt=now)
    from app.core.research.runs import resume_after_input
    return await resume_after_input(await store.save(task),user)


@router.post("/{task_id}/benchmarks/{video_id}/quotes")
async def confirm_quotes(task_id: str, video_id: str, request: Request, user: CurrentUser = judge):
    check_origin(request)
    args = await body(request, BenchmarkQuotes, 120_000)
    if not args.openingText.strip() or not args.closingText.strip():
        raise ApiError(400, "开头和结尾都需要填写已核对的原句。")
    task = await store.read(task_id, args.revision)
    video = next((v for v in task["benchmarks"] if v["id"] == video_id), None)
    if video is None:
        raise ApiError(404, "本期队列中没有这条对标。")
    standard_id = video.get("standardScriptId")
    if "standardScriptId" in args.model_fields_set:
        standard_id = args.standardScriptId
        if standard_id is not None and get_standard_script(standard_id) is None:
            raise ApiError(422, "该标准稿不在目录中，请刷新后重新选择。")
    quotes_changed = (video.get("openingText"), video.get("closingText")) != (args.openingText, args.closingText)
    if not quotes_changed and video.get("standardScriptId") == standard_id:
        return store.public(task)
    if quotes_changed:
        video.update(openingText=args.openingText, closingText=args.closingText,
                     quotesBy=user.name, quotesAt=store.timestamp())
    if standard_id is None:
        video.pop("standardScriptId", None)
    else:
        video["standardScriptId"] = standard_id
    results = [r for r in task.get("scriptResults", []) if r["benchmarkId"] != video_id]
    if video_id in task["acceptedIds"]:
        covered = {r.get("benchmarkId") for r in results}
        complete = bool(results) and set(task["acceptedIds"]).issubset(covered)
        if results:
            task["scriptResults"] = results
        else:
            task.pop("scriptResults", None)
        task["scriptId"] = results[0]["scriptId"] if complete else None
    from app.core.research.runs import resume_after_input
    return await resume_after_input(await store.save(task),user,changed="quotes")


@router.delete("/{task_id}/benchmarks/{video_id}")
async def delete_benchmark(task_id: str, video_id: str, request: Request, revision: int | None = None,
                           user: CurrentUser = judge, reason: Annotated[str, Field(max_length=600)] = ""):
    check_origin(request)
    task = await store.read(task_id)
    remaining = [v for v in task["benchmarks"] if v["id"] != video_id]
    if len(remaining) == len(task["benchmarks"]):
        if video_id in task["removedIds"] or any(row["videoId"] == video_id for row in task.get("rejectedBenchmarks", [])):
            return store.public(task)
        raise ApiError(404, "当期对标中没有这条视频。")
    if revision is not None and revision != task["revision"]:
        raise ApiError(409, "任务已更新，请刷新后重试。")
    if not reason.strip():
        raise ApiError(400, "请填写打回原因，供本期补位和复核使用。")
    video = next(v for v in task["benchmarks"] if v["id"] == video_id)
    fields = ("platform","publishedAt","likes","followerCount","commerce","sameCategory","sameSellingPoint",
              "liveClip","feedAd","productCards","productEvidenceUrl","interactionEvidenceUrl","sourceUrl",
              "searchUrl","query","searchQuery","similarityEvidence","eligibilityMissing","benchmarkCheck",
              "openingText","closingText","benchmarkPublicationWindow")
    task.setdefault("rejectedBenchmarks", []).append({"videoId": video_id, "title": video["title"], "url": video["url"],
        "reason": reason.strip(), "by": user.name, "at": store.timestamp(),"replacementPending":True,
        "snapshot":{key:video[key] for key in fields if key in video}})
    task["benchmarks"] = remaining
    task["removedIds"].append(video_id)
    if video_id in task["acceptedIds"]:
        select_benchmarks(task, [key for key in task["acceptedIds"] if key != video_id])
    from app.core.research.evidence import category_terms
    from app.core.review_decisions import insert_decision
    try:
        await insert_decision(user.name, "task", task_id, "benchmarks", "reject", reason.strip(),
                              {"videoId": video_id, "title": video["title"], "url": video["url"]})
    except Exception:
        log.exception("Could not record benchmark rejection memory")
    points = task.get("points") or []
    category = task.get("category") or ""
    primary = (points[0].get("searchTerm") or points[0].get("label") or "").strip() if points else ""
    current = task.get("benchmarkSearchQueries") or task.get("searchQueries") or [task.get("query")]
    rejected_query = video.get("searchQuery") or video.get("query")
    queries = [q for q in current if q and q != rejected_query]
    alternatives = [f"{point.get('searchTerm') or point.get('label')} {category}".strip()
                    for point in points[1:]]
    alternatives.extend(f"{primary} {term}".strip() for term in category_terms(category) if term)
    for term in reason.replace("，", " ").replace("。", " ").split():
        if 2 <= len(term) <= 12:
            alternatives.append(f"{primary} {category} {term}".strip())
            break
    queries.extend(alternatives)
    task["benchmarkSearchQueries"] = list(dict.fromkeys(q for q in queries if q))[:10]
    saved = await store.save(task)
    from app.core.research.runs import start
    try:
        queued = await start(task_id, "benchmarks", task["revision"], user)
    except ApiError:
        return saved
    return {**saved, "continuedRun": queued}


@router.post("/{task_id}/benchmarks/reject-round")
async def reject_benchmark_round(task_id: str, args: RejectBenchmarkRound, request: Request, user: CurrentUser = judge):
    check_origin(request)
    task = await store.read(task_id)
    require_stage(task, "benchmarks")
    queries = list(dict.fromkeys(" ".join(term.split()) for term in args.searchQueries))
    history = task.get("rejectedBenchmarkRounds", [])
    if history and (history[-1]["revision"], history[-1]["reason"], history[-1]["nextSearchQueries"]) == (
            args.revision, args.reason, queries):
        return store.public(task)
    if args.revision != task["revision"]:
        raise ApiError(409, "任务已更新，请刷新后重试。")
    report = task.get("sourceReports", {}).get("benchmarks") or {}
    if not (task["benchmarks"] or report.get("searches") or report.get("collectedAt")):
        raise ApiError(409, "本轮还没有可打回的对标搜索记录。")

    candidates = [{key: row[key] for key in ("id", "title", "url", "publishedAt", "searchQuery") if key in row}
                  for row in task["benchmarks"]]
    history.append({"revision": args.revision, "reason": args.reason, "by": user.name, "at": store.timestamp(),
                    "searchQueries": task.get("searchQueries") or [task["query"]], "nextSearchQueries": queries,
                    "benchmarkPublicationWindow": report.get("benchmarkPublicationWindow"),
                    "candidates": candidates, "acceptedIds": list(task["acceptedIds"]),
                    "searches": report.get("searches", [])})
    task["rejectedBenchmarkRounds"] = history
    clear_benchmarks(task)
    task["benchmarkSearchQueries"] = queries
    refresh_query(task)
    task.pop("flow", None)
    if (task.get("lastImport") or {}).get("stage") == "benchmarks":
        task["lastImport"] = None
    return await store.save(task)


class AdoptCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


@router.post("/{task_id}/script-candidates/{candidate_id}/adopt")
async def adopt_script_candidate(task_id: str, candidate_id: str, args: AdoptCandidate,
                                 request: Request, user: CurrentUser = author):
    check_origin(request)
    from app.core.research.script_candidates import adopt_candidate
    return await adopt_candidate(task_id, user, candidate_id, args.revision)