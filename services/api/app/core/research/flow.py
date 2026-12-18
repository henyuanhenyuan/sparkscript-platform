"""Advance the same research until it needs a person, a source, or more evidence."""
import asyncio
from app.core.research import settlement_preview as settlement_preview, sources as research_sources, store as store
from app.core.errors import ApiError
from app.core.research.evidence import current_step
from app.core.research.rankings import analysis_basis
from app.core.buyin_snapshots import pending_snapshot
from app.core.research.gmv import PartialReportMismatch
from app.core.research.policy import settlement_preview_allowed


STAGE_NAMES = {"discovery": "近三个月同商品挂车视频采样", "buyin": "巨量百应商品视频 GMV 前十", "analysis": "视频卖点提炼与原文对照",
               "benchmarks": "全网同品类卖点对标", "script": "脚本生成"}
ACTIONS = {"discovery":"discovery", "buyin":"buyin", "analysis":"analyze",
           "benchmarks":"benchmarks", "script":"generate"}


async def advance(task_id, revision, user, run_id, execute_action, emit):
    task = await store.read(task_id, revision)
    attempted = set()
    checked_second_report = False
    # The run owns the flow before it executes anything. Without this, a failing
    # action can be misreported as a stale task and hide its real reason.
    if (task.get("flow") or {}).get("runId") != run_id:
        task["flow"] = {"status": "running", "stage": task["step"], "reason": "正在继续本期研究。",
                        "waitReason": None, "runId": run_id}
        task = await store.persist(task)

    async def mark(status, reason, wait_reason=None, next_action=None):
        task["flow"] = {"status": status, "stage": "script" if task["step"] == "complete" else task["step"],
                        "reason": reason, "waitReason": wait_reason, "nextAction": next_action, "runId": run_id}
        return await store.persist(task)

    async def wait_after_failure(reason, wait_reason, next_action=None):
        nonlocal task
        # An action may have already committed a checkpoint before the model or
        # source failed. Always surface that real reason; the revision-checked
        # persist below still refuses to overwrite a genuinely newer task.
        task = await store.read(task_id)
        return await mark("waiting", reason, wait_reason, next_action)

    async def run_action(action, **kwargs):
        """Retry a transient source/model failure once against the latest revision."""
        nonlocal task
        for attempt in range(2):
            try:
                return await execute_action(task_id, action, task["revision"], user, emit, **kwargs)
            except ApiError as exc:
                # A concurrent explicit edit may move the revision while the
                # source/model call is in flight. Re-read and retry that case
                # instead of failing the whole stage.
                revision_conflict = exc.status == 409 and "研究数据在本次操作期间已更新" in exc.message
                if (exc.status in (401, 403, 409) and not revision_conflict) or attempt:
                    raise
                task = await store.read(task_id)
                await asyncio.sleep(.5 if revision_conflict else 1.5)
        raise AssertionError("unreachable")

    while True:
        stage = task["step"]
        if stage == "complete":
            return await mark("completed", "已完成本任务，生成的稿件已存入脚本库。")
        if stage == "buyin" and settlement_preview_allowed(task):
            if settlement_preview.overview(task)["status"] == "available":
                await mark("running", "正在分析本商品已保存的结算榜视频原文。")
                try:
                    await settlement_preview.analyze(task, user)
                except ApiError as exc:
                    if exc.status in (401, 403, 409):
                        raise
                    return await wait_after_failure(exc.message, "settlement_preview")
                task = await store.read(task_id)
            if settlement_preview.adopt(task, user):
                task["step"] = current_step(task)
                if task.get("autoMode"):
                    await mark("running", "已采用同商品结算榜卖点和原话，正在自动继续后续环节。")
                    continue
                return await mark("waiting", "已使用同商品结算榜保存卖点和原话，可进入第 3 步。真实 GMV 可单独核验。",
                                  "settlement_analysis")
        if stage == "analysis" and not checked_second_report and not task.get("settlementAnalysis"):
            checked_second_report=True
            other="gmv" if analysis_basis(task)=="settlement" else "settlement"
            # Only use an already captured, task-specific second board; a missing second metric never blocks analysis.
            pending=await asyncio.to_thread(pending_snapshot,task,research_sources.buyin_sku(task),metric=other)
            if pending:
                status=await research_sources.buyin_status(task)
                if status.get("mode")=="snapshot" and status.get("rankingMetric")==other and status["ready"]:
                    await mark("running","正在保存本商品另一份已核对的百应榜单。")
                    await emit("workflow.stage",{"workflowStage":"buyin","rankingMetric":other,"messageText":"正在读取另一份独立榜单。"})
                    try:
                        task = await run_action("buyin", ranking_metric=other)
                    except ApiError as exc:
                        if exc.status in (401,403,409):
                            raise
                        task["sourceReports"].setdefault("buyin",{}).setdefault("warnings",[]).append(
                            "另一份榜单尚未完成，已保留其快照及当前分析依据。"+exc.message)
        if stage == "analysis" and task["points"] and not task["category"]:
            from app.core.research.categories import infer_category
            inferred = infer_category(task.get("productName") or "")
            if inferred:
                task["category"] = inferred
                task["flow"] = {**(task.get("flow") or {}), "status": "running", "stage": "benchmarks",
                                "reason": "已自动补充商品品类，正在检索对标。", "waitReason": None,
                                "runId": run_id}
                await store.persist(task)
                continue
            return await mark("waiting", "请补充商品品类，保存后即可用主卖点和品类搜索对标。", "evidence",
                              "add_category")
        if stage == "analysis" and "speech" not in attempted:
            from app.core.research.speech import ranked_needing_speech, blocking_reason
            if ranked_needing_speech(task):
                attempted.add("speech")
                await mark("running","正在提取百应前十作品的完整口播与逐句截图。")
                task = await run_action("buyin_speech")
                if ranked_needing_speech(task):
                    return await mark("waiting",blocking_reason(task), "transcripts", "connect_buyin")
        if stage == "benchmarks" and len(task["benchmarks"]) >= task["candidateCount"]:
            return await mark("waiting", "本期候选已就绪，请选择采用的对标作品。", "review", "review")
        if stage == "script":
            if task.get("scriptCandidateBatch"):
                return await mark("waiting", "已生成脚本候选，请比较并采用一份。", "candidates", "review_candidates")
            if not task.get("autoMode"):
                return await mark("waiting", "请选择达人和候选数量，生成完整脚本候选。", "candidates", "review_candidates")
            if len(task.get("points") or []) < 3:
                return await mark("waiting", "脚本候选需要排名前三的三条商品卖点，请先在卖点分析补齐。", "evidence", "retry_analysis")
            if not task.get("creatorId") and not task.get("aiCreator"):
                from app.core.research import ai_creator
                try:
                    task["aiCreator"] = await ai_creator.generate(task)
                    task["creatorMode"] = "ai"
                except Exception:  # noqa: BLE001 - generation must still try a neutral voice
                    task["creatorMode"] = "library"
                await store.persist(task)
        if stage in attempted:
            if (stage == "benchmarks" and not task.get("selfReferenceBenchmarks")
                    and len(task["benchmarks"]) < task["candidateCount"]):
                rounds = int(task.get("benchmarkSearchRounds") or 0)
                if rounds < 2:
                    from app.core.research.evidence import expand_benchmark_queries
                    added = expand_benchmark_queries(task)
                    if added:
                        task["benchmarkSearchRounds"] = rounds + 1
                        task["flow"] = {**(task.get("flow") or {}), "status": "running", "stage": "benchmarks",
                                        "reason": f"对标候选不足，正在进行第 {rounds + 1} 轮扩展检索。",
                                        "waitReason": None, "nextAction": "search_more", "runId": run_id}
                        await store.persist(task)
                        attempted.discard("benchmarks")
                        continue
            if stage == "benchmarks" and not task["benchmarks"] and task.get("autoMode"):
                from app.core.research.self_benchmarks import create_self_benchmarks
                if create_self_benchmarks(task):
                    task["flow"] = {**(task.get("flow") or {}), "status": "running", "stage": "benchmarks",
                                    "reason": "搜索来源没有可用候选，已改用本商品自己的原视频作为写作参考。",
                                    "waitReason": None, "nextAction": "generate", "runId": run_id}
                    await store.persist(task)
                    continue
            if stage == "benchmarks" and task["benchmarks"]:
                # Do not dead-end on a target count the source cannot supply.
                # Only genuine candidates are present. In auto mode adopt them
                # so the task can still reach generated content; otherwise let
                # the operator review the verified subset.
                if task.get("autoMode"):
                    from app.core.research.evidence import select_benchmarks
                    chosen = task["benchmarks"][:max(1, min(task["candidateCount"], len(task["benchmarks"])))]
                    select_benchmarks(task, [row["id"] for row in chosen])
                    task.update(reviewed=True, reviewedBy="auto", reviewedAt=store.timestamp(),
                                batchPresented=True)
                    task["flow"] = {**(task.get("flow") or {}), "status": "running", "stage": "script",
                                    "reason": f"已自动采用 {len(chosen)} 条已核实候选，正在生成脚本。",
                                    "waitReason": None, "nextAction": "generate", "runId": run_id}
                    await store.persist(task)
                    continue
                return await mark("waiting",
                                  f"已取得 {len(task['benchmarks'])}/{task['candidateCount']} 条合格候选，"
                                  "来源未能继续补充；可先审核现有候选。",
                                  "review", "review_partial")
            reasons = {"discovery":"本次没有取得可用的采样回执，请检查来源或导入视频。",
                       "buyin":f"单份百应榜单已有 {max(len(task.get('buyin',[])),len(task.get('settlement',[])))}/10 条，请补充本商品的结算榜或精确 GMV 榜。",
                       "analysis":"尚缺有原句支持的卖点，请核对百应榜单对应的视频口播。",
                       "benchmarks":f"已取得 {len(task['benchmarks'])}/{task['candidateCount']} 条候选，可补充来源或重新搜索。"}
            actions = {"discovery": "import_discovery", "buyin": "connect_buyin",
                       "analysis": "retry_analysis", "benchmarks": "search_more"}
            return await mark("waiting", reasons.get(stage, "本环节仍缺资料，请查看当前任务。"), "evidence",
                              actions.get(stage))
        if stage == "buyin":
            source = await research_sources.buyin_status(task)
            if not source["ready"]:
                if source.get("partial"):
                    return await mark("waiting", source["reason"], "evidence", "read_buyin")
                return await mark("waiting", source["reason"], "authorization", "connect_buyin")
        attempted.add(stage)
        message = "正在执行" + STAGE_NAMES[stage] + "。"
        await mark("running", message)
        await emit("workflow.stage", {"workflowStage":stage, "messageText":message})
        try:
            kwargs = {}
            if stage == "script":
                # Auto mode prioritizes producing a usable first draft. The
                # operator can ask for more candidates after reviewing it.
                kwargs["candidate_count"] = 1 if task.get("autoMode") else max(
                    1, min(5, int(task.get("scriptCandidateCount") or 3)))
            task = await run_action(ACTIONS[stage], **kwargs)
            if stage == "script" and task.get("scriptCandidateBatch") and (task.get("flow") or {}).get("status") == "waiting":
                return task
        except research_sources.BuyinSourceUnavailable as exc:
            return await wait_after_failure(exc.message, "authorization")
        except PartialReportMismatch as exc:
            return await wait_after_failure(exc.message, "evidence")
        except ApiError as exc:
            if exc.status in (401, 403, 409) or not (400 <= exc.status <= 599):
                raise
            if stage == "analysis" and exc.status >= 500:
                return await wait_after_failure(exc.message, "analysis_retry")
            if stage == "benchmarks" and task.get("autoMode"):
                from app.core.research.self_benchmarks import create_self_benchmarks
                if create_self_benchmarks(task):
                    task["flow"] = {**(task.get("flow") or {}), "status": "running", "stage": "benchmarks",
                                    "reason": "对标搜索不可用，已改用本商品自己的原视频作为写作参考。",
                                    "waitReason": None, "nextAction": "generate", "runId": run_id}
                    await store.persist(task)
                    continue
            wait_reason = "authorization" if stage == "buyin" and any(
                word in exc.message for word in ("登录", "授权", "绑定")
            ) else "evidence"
            return await wait_after_failure(exc.message, wait_reason)