"""Execute the same verified workflow for synchronous requests and SSE runs."""

from urllib.parse import parse_qs, unquote, urlsplit

from app.core.research import sources as research_sources, store as store
from app.core.errors import ApiError
from app.core.research.rankings import analysis_videos,batch_metric,mark_received
from app.core.research.stages import completed_discovery_report
from app.core.research.evidence import (apply_product_resolution, benchmark_publication_window, clear_benchmarks, ingest,
                                       merge_discovery_leads, on_domain, reconcile_checked_samples,
                                       refresh_query, require_stage, video_key)



def discovery_receipts(task, report):
    """Keep earlier observations when a cart-only lookup returns a partial video."""
    saved_leads = task.get("sourceReports", {}).get("discovery", {}).get("leads", [])
    saved = {video_key(v["url"]): v for v in [*saved_leads, *task.get("discoveryPool", [])]}
    observed = {}
    for record in [*report["leads"], *report["rows"]]:
        key = video_key(record["url"])
        old = observed.get(key, saved.get(key, {}))
        update = {
            k: v for k, v in record.items()
            if v is not None and not (k in ("description", "title", "transcript") and v == "" and old.get(k))
        }
        if old.get("productCards") and update.get("productCards"):
            from app.core.benchmark_carts import merge_cards
            update["productCards"] = merge_cards(old.get("productCards"), update["productCards"])
        if not update.get("cardChecked") and not update.get("productCards") and (old.get("cardChecked") or old.get("productCards")):
            update.pop("cardChecked", None)
            update.pop("productCards", None)
        observed[key] = {**old, **update}
    historical = [v for v in saved_leads if video_key(v["url"]) not in observed]
    return list(observed.values()), historical


def search_history(task, report, collected_at, stage="benchmarks"):
    history = list(task.get("sourceReports", {}).get(stage, {}).get("searches", []))
    planned = set(task.get("searchQueries") or [task["query"]])
    present = {row["id"] for row in task.get("benchmarks" if stage == "benchmarks" else "discoveryPool", [])}
    incoming = {video_key(row["url"]): row for row in report.get("rows", [])}
    if stage == "discovery":
        incoming.update((video_key(row["url"]), row) for row in report.get("leads", []))
        present.update(incoming)
    for receipt in report.get("searches") or []:
        url = receipt.get("searchUrl")
        actual = receipt.get("searchQuery") or receipt["query"]
        parts = urlsplit(url) if url else None
        if not url:
            # A configured, potentially private SearXNG address stays inside the collector.
            evidence = [actual] if receipt.get("provider") == "SearXNG" and receipt.get("searchQuery") else []
        elif on_domain(url, "douyin.com"):
            prefix = "/search/"
            evidence = [unquote(parts.path[len(prefix):].removesuffix("/"))] if parts.path.startswith(prefix) else []
        else:
            params = parse_qs(parts.query)
            evidence = [q for key in ("q", "wd", "word", "keyword", "search_query", "text", "query") for q in params.get(key, [])]
        query_matches = receipt["query"] in planned if stage == "benchmarks" else actual == receipt["query"]
        if not query_matches or actual not in evidence:
            raise ApiError(502, "采集回执的检索词或来源搜索页与本轮计划不符。")
        status = receipt.get("status", "completed")
        count = receipt.get("candidates")
        if (status == "failed") != (count is None):
            raise ApiError(502, "搜索失败回执须标明结果未知；已执行成功的回执须提供实际返回条数。")
        linked = []
        if count:
            observed = {video_key(str(value)) for value in receipt.get("candidateUrls", [])}
            linked = [key for key, row in incoming.items() if key in present and (
                key in observed or url and row.get("searchUrl") == url and (row.get("searchQuery") or row.get("query")) == actual)]
        saved = {k: v for k, v in receipt.items() if k != "candidateUrls"}
        if stage == "benchmarks" and report.get("benchmarkPublicationWindow"):
            saved["benchmarkPublicationWindow"] = report["benchmarkPublicationWindow"]
        history.append({**saved, "status": status, "collectedAt": collected_at, "candidateIds": linked})
    return history


async def execute(task_id, action, revision, user, progress=None, *, ranking_metric=None):
    task = await execute_action(task_id, action, revision, user, progress, ranking_metric=ranking_metric)
    return store.public(task)


async def execute_action(task_id, action, revision, user, progress=None, *, ranking_metric=None,
                         candidate_count=None, candidate_id=None, candidate_reason=None):
    """Return the authoritative task for a workflow that will continue after this action."""
    task = await store.read(task_id, revision)
    stage = {"analyze": "analysis", "generate": "script", "rewrite_candidate": "script"}.get(action, action)
    require_stage(task, stage)

    async def emit(name, payload):
        if progress is not None:
            await progress(name, payload)

    if action=="benchmark_carts":
        from app.core import benchmark_carts
        await benchmark_carts.collect(task,emit,store.timestamp)
        return await store.persist(task)
    if action=="benchmark_linked":
        from app.core import benchmark_linked
        await benchmark_linked.replace(task,emit,store.timestamp)
        return await store.persist(task)
    if action in ("buyin_speech","benchmark_speech"):
        from app.core.research import speech as research_speech
        await research_speech.prepare(task,"buyin" if action=="buyin_speech" else "benchmarks",progress,actor_id=user.id)
        return await store.persist(task)

    if action == "analyze":
        from app.core.research.analysis import analyze_evidence
        from app.core.research import speech as research_speech

        videos = analysis_videos(task)
        if research_speech.ranked_needing_speech(task):
            await research_speech.prepare(task,"analysis",progress,actor_id=user.id)
            if research_speech.ranked_needing_speech(task):
                flow=task.get("flow") or {}
                if flow.get("status")!="running":
                    flow.update(status="waiting",stage=task["step"],waitReason="transcripts",
                                reason=research_speech.blocking_reason(task))
                    task["flow"]=flow
                return await store.persist(task)
            flow = task.get("flow") or {}
            if flow.get("status") != "running":
                flow.update(status="waiting", stage="analysis", waitReason="analysis",
                            reason="口播检查结果已保存，等待卖点分析。")
                task["flow"] = flow
            await store.persist(task, checkpoint=True)
            videos = analysis_videos(task)
        await emit("evidence.start", {"total": len(videos)})
        kwargs = {"progress": progress} if progress is not None else {}
        points = await analyze_evidence(store.public(task), user, **kwargs)
        await emit("evidence.rank", {"count": len(points)})
        if points and not task.get("category"):
            from app.core.research.categories import infer_category
            task["category"] = infer_category(task.get("productName") or "")
        if task["points"] != points:
            def ranked_evidence(items):
                return [{key: value for key, value in point.items() if key != "writingBrief"} for point in items]

            evidence_changed = ranked_evidence(task["points"]) != ranked_evidence(points)
            task["points"] = points
            if evidence_changed:
                if not task["acceptedIds"]:
                    clear_benchmarks(task)
                refresh_query(task)
        flow = task.get("flow") or {}
        if points and flow.get("status") != "running" and flow.get("waitReason") in {"transcripts", "analysis", "analysis_retry"}:
            missing_category = not task.get("category")
            flow.update(status="waiting", stage="analysis" if missing_category else "benchmarks", waitReason="evidence",
                        reason="卖点分析已完成。请补充商品品类，保存后即可检索对标。" if missing_category
                        else "卖点分析已完成，可以继续检索本商品的内容对标。")
            task["flow"] = flow
    elif action == "generate":
        if candidate_count is None:
            raise ApiError(422, "请先生成脚本候选并指定候选数量。")
        from app.core.research.script_candidates import generate_candidates
        return await generate_candidates(task, user, progress, count=candidate_count)
    elif action == "rewrite_candidate":
        from app.core.research.script_candidates import rewrite_candidate
        return await rewrite_candidate(task, user, progress, candidate_id=candidate_id or "",
                                       reason=candidate_reason or "")
    else:
        source_task = {**task, "requestedRankingMetric": ranking_metric} if ranking_metric else task
        request_info = {"source": action}
        benchmark_window = None
        moved = []
        if action == "benchmarks":
            from app.core import benchmark_publication
            moved = benchmark_publication.revisit(task)
            benchmark_window = benchmark_publication_window()
            request_info["benchmarkPublicationWindow"] = benchmark_window
            source_task = {**task, "benchmarkPublicationWindow": benchmark_window}
        await emit("source.request", request_info)
        report = await research_sources.collect(source_task, action)
        if benchmark_window:
            report["benchmarkPublicationWindow"] = benchmark_window
        if ranking_metric and report["rows"] and batch_metric(report)!=ranking_metric:
            raise ApiError(409,"当前来源的排序指标与指定榜单不符，已保留现有数据。")
        has_observations = bool(report["rows"] or report["leads"])
        evidence_stage = "discovery" if action == "carts" else action
        await emit("source.received", {"count": len(report["rows"]), "leads": len(report["leads"])})
        if report["resolvedProductUrl"]:
            apply_product_resolution(task, report["resolvedProductUrl"])
        for field in ("productName", "category"):
            if not task[field] and (report.get(field) or "").strip():
                task[field] = report[field].strip()
        refresh_query(task)
        if evidence_stage == "discovery":
            from app.core.research.similarity import annotate_discovery
            current, historical = discovery_receipts(task, report)
            report["rows"], report["leads"] = await annotate_discovery(task, current, historical)
        if report["rows"]:
            if not report["sourceUrl"]:
                raise ApiError(502, "来源报告缺少可追溯的 sourceUrl。")
            observed_on = None
            if action == "buyin" and report.get("snapshot"):
                from datetime import datetime
                from app.core.research.evidence import CHINA
                observed_on=datetime.fromisoformat(report["snapshot"].get("capturedAt") or report["snapshot"]["observedAt"]).astimezone(CHINA).date()
            ingest(task, evidence_stage, report, observed_on=observed_on,
                   official_rows=action=="buyin" and (report.get("snapshot") or {}).get("evidenceType")=="official_report_rows",
                   benchmark_window=benchmark_window)
            task["lastImport"].update(method="collection", actor=user.name, observedAt=store.timestamp())
        elif not report["warnings"]:
            report["warnings"].append("来源没有返回可核验的视频。可补充来源或导入授权报告。")
        if evidence_stage == "discovery":
            reconcile_checked_samples(task, report["leads"])
        collected_at = store.timestamp()
        leads = merge_discovery_leads(task, report["leads"]) if evidence_stage == "discovery" else report["leads"]
        if action == "benchmarks":
            leads = benchmark_publication.retain_leads(task, moved, leads, benchmark_window)
            if moved and (task.get("flow") or {}).get("waitReason") == "review" and len(task["benchmarks"]) < task["candidateCount"]:
                task["flow"].update(waitReason="evidence", reason=f"已核实 {len(task['benchmarks'])}/{task['candidateCount']} 条本期候选，请继续补搜。")
        attempted = {"dy_" + key for key in report.get("cardAttemptedIds", [])}
        format_attempts = {"dy_" + key for key in report.get("formatAttemptedIds", [])}
        if attempted or format_attempts:
            for record in [*leads, *task.get("discoveryPool", [])]:
                key = video_key(record["url"])
                if key in attempted:
                    record["cartAttemptAt"] = collected_at
                if key in format_attempts:
                    record["formatAttemptAt"] = collected_at
        source_report = {"warnings": report["warnings"], "leads": leads, "referenceProductUrl": task["productUrl"],
                         "sourceUrl": report["sourceUrl"], "collectedAt": collected_at}
        if action == "buyin":
            previous = task["sourceReports"].get("buyin",{})
            for key in ("acceptedAt","lastSnapshotId","snapshot","rankings"):
                if key in previous:
                    source_report[key] = previous[key]
            if report["rows"]:
                mark_received(task,source_report,collected_at,report.get("snapshot"))
        if evidence_stage == "discovery":
            previous = task["sourceReports"].get("discovery", {})
            source_report["searches"] = search_history(task, report, collected_at, "discovery")
            for key in ("importedAt", "searchSucceeded", "successfulSourceUrl"):
                if key in previous:
                    source_report[key] = previous[key]
            if completed_discovery_report(previous):
                source_report.update(searchSucceeded=True,successfulSourceUrl=previous.get("successfulSourceUrl") or previous["sourceUrl"])
            succeeded = report.get("searchSucceeded")
            if action == "discovery" and report.get("sourceUrl") and (
                succeeded is True or succeeded is None and has_observations
            ):
                source_report.update(searchSucceeded=True, successfulSourceUrl=report["sourceUrl"])
        if action == "benchmarks":
            source_report["round"] = len(task.get("rejectedBenchmarkRounds") or []) + 1
            source_report["plannedQueries"] = list(task.get("searchQueries") or [task["query"]])
            source_report["benchmarkPublicationWindow"] = benchmark_window
            source_report["searches"] = search_history(task, report, collected_at)
            source_report["searchedProviders"] = list(dict.fromkeys(
                item["provider"] for item in source_report["searches"]
                if item.get("provider") and item["status"] != "failed"
            ))
            observed_ids={video_key(r["url"]) for r in report["rows"]}
            for row in task["benchmarks"]:
                if row["id"] in observed_ids:
                    row["sourceCollectedAt"]=collected_at
            for field in ("linkedReplacementHistory","linkedReplacement"):
                if field in task["sourceReports"].get("benchmarks",{}):
                    source_report[field]=task["sourceReports"]["benchmarks"][field]
            if previous_cart:=(task["sourceReports"].get("benchmarks") or {}).get("cartLookup"):
                source_report["cartLookup"]=previous_cart
        task["sourceReports"][evidence_stage] = source_report
        receipts = [*report["rows"], *report["leads"]]
        await emit("source.verified", {"count": task["lastImport"]["distinctEligible"] if report["rows"] else 0,
                   "checked": sum(bool(v.get("cardChecked")) for v in receipts),
                   "cards": sum(bool(v.get("productCards")) for v in receipts)})
    return await store.persist(task)