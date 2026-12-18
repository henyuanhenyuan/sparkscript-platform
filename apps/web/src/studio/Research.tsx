import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, ChevronRight, Fingerprint, Search } from "lucide-react";
import { Link, useRouter } from "../core/router";
import { api } from "../core/api";
import type { Session } from "../core/types";
import {
  research,
  researchPath,
  stageLabels,
  nameOf,
  type Stage,
  type Research,
} from "./researchApi";
import {
  can,
  Empty,
  Field,
  fmtDate,
  Header,
  Loading,
  number,
  Problem,
  Source,
  useAction,
  usePageRead,
  value,
} from "./shared";
import { LiveProgress, useRunStream, type RunAction } from "./runStream";
import { ImportPanel, type Save } from "./SourceVideos";
import { BuyinRankings, RankedCitation } from "./BuyinRankTables";
import {
  basis,
  rankingNames,
  rankingPeriod,
  rankingRows,
  rankingsProgress,
  type RankingMetric,
} from "./buyinRankings";
import { BuyinStage } from "./BuyinStage";
import { SettlementPreview } from "./SettlementPreview";
import { BenchmarkRoundActions, Review } from "./BenchmarkReview";
import { GenerationControls } from "./BatchGeneration";
import { SourceReport } from "./SourceReport";
import { CartCheck } from "./CartCheck";
import { SampleQuota } from "./SampleQuota";
import {
  stages,
  stageHref,
  viewStage,
  requirements,
  frontier,
  stageViewState,
  nextAfterSuccess,
} from "./stageAccess";
import { StageNavigation, StagePager, Worksheets } from "./StageNavigation";
import { ContinuousResearch } from "./ContinuousResearch";
import type { BuyinAvailability } from "./buyinHandoff";
import { resumeSavedResearch } from "./resumeSavedResearch";
import { SpeechSlices } from "./SpeechSlices";
import { SpeechRecovery } from "./SpeechRecovery";
import { AnalysisOriginals } from "./AnalysisOriginals";
import { SellingPointWriting } from "./SellingPointWriting";

const FormatChart = lazy(() => import("./FormatChart"));
const stageDetails = [
  "根据商品名称或链接检索近三个月抖音同款与相似商品的带货视频",
  "查看本商品的逐视频结算金额榜与精确成交 GMV 榜",
  "从视频口播原文中归纳主副卖点",
  "围绕原商品，按主卖点和关联品类检索抖音视频",
  "用已确认的证据生成脚本候选",
];
export function ResearchDetail({
  id,
  session,
  data,
}: {
  id: string;
  session: Session;
  data: ReturnType<typeof usePageRead<Research>>;
}) {
  const action = useAction();
  const { navigate, search } = useRouter();
  const [edit, setEdit] = useState(false);
  const [launch] = useState(() =>
    window.history.state?.createdTask === id
      ? { error: String(window.history.state?.startError || "") }
      : null,
  );
  const [notice, setNotice] = useState(
    launch?.error ? "研究已创建，启动连续执行时遇到问题：" + launch.error : "",
  );
  const [buyinStatus, setBuyinStatus] = useState<BuyinAvailability>("checking");
  const visits = useRef(0);
  const following = useRef<number | null>(launch && !launch.error ? 0 : null);
  useEffect(() => {
    if (launch) window.history.replaceState(null, "", window.location.href);
  }, [launch]);
  type Intent = { before: Research; from: Stage; visit: number };
  const runIntent = useRef<Intent | null>(null),
    completedIntent = useRef<Intent | null>(null);
  const stream = useRunStream(
    id,
    (operation, ownSuccess, continuedRunId) => {
      if (continuedRunId) {
        if (ownSuccess && runIntent.current?.visit === visits.current)
          following.current = visits.current;
        completedIntent.current = null;
        runIntent.current = null;
        data.reload();
        return;
      }
      if (operation === "continue") {
        if (following.current === visits.current)
          completedIntent.current = null;
        runIntent.current = null;
        data.reload();
        return;
      }
      completedIntent.current = ownSuccess ? runIntent.current : null;
      runIntent.current = null;
      data.reload();
    },
    data.reload,
  );
  const task = data.data;
  const labels = stageLabels;
  const verifiedFormats = task?.discovery.formatStats;
  const showingVerifiedFormats = Boolean(verifiedFormats && task && task.discovery.total > 0);
  const showingLeadFormats = Boolean(task && !showingVerifiedFormats && (task.discovery.leadFormatTotal ?? 0) > 0);
  const displayedFormats = showingVerifiedFormats ? verifiedFormats : task?.discovery.leadFormatStats;
  const taskRevision = task?.revision;
  const historicalRevision = stream.history ? stream.display?.resultRevision : undefined;
  const reloadTask = data.reload;
  useEffect(() => {
    // The detail read can finish just before the concurrent run lookup sees a completion.
    if (taskRevision !== undefined && historicalRevision !== undefined && historicalRevision > taskRevision) {
      reloadTask();
    }
  }, [taskRevision, historicalRevision, reloadTask]);
  const requested = search.get("stage");
  const taskRequirements = useMemo(() => (task ? requirements(task) : null), [task]);
  const current = taskRequirements ? frontier(taskRequirements) : "discovery";
  const stage = viewStage(requested, current);
  const discoverySummary = task?.sourceReports?.discovery;
  const needsDiscovery = stage === "discovery" && task && discoverySummary && (
    (discoverySummary.leadCount && !discoverySummary.leads) ||
    (discoverySummary.searchCount && !discoverySummary.searches)
  );
  const discoveryDetails = usePageRead(needsDiscovery ? `${id}:${task.revision}:discovery` : "no-discovery-report",
    signal => needsDiscovery ? research.sourceReport(id, "discovery", signal) : Promise.resolve(undefined));
  useEffect(() => {
    function historyVisit() {
      visits.current++;
      following.current = null;
      completedIntent.current = null;
      setNotice("");
      setEdit(false);
    }
    window.addEventListener("popstate", historyVisit);
    return () => window.removeEventListener("popstate", historyVisit);
  }, []);
  useEffect(() => {
    if (!task) return;
    if (following.current === visits.current && stage !== current) {
      const usedSettlement = stage === "buyin" && task.flow?.waitReason === "settlement_analysis";
      if (usedSettlement) following.current = null;
      navigate(stageHref(id, usedSettlement ? "analysis" : current, search), { replace: true });
      return;
    }
    const intent = completedIntent.current;
    if (intent && intent.before !== task) {
      completedIntent.current = null;
      const next =
        intent.visit === visits.current && stage === intent.from
          ? nextAfterSuccess(intent.before, task, intent.from)
          : null;
      if (next) {
        setNotice(
          "第 " +
            (stages.indexOf(intent.from) + 1) +
            " 步已完成，已进入" +
            labels[next] +
            "。",
        );
        navigate(stageHref(id, next, search));
        return;
      }
    }
    if (requested !== stage) {
      navigate(stageHref(id, stage, search), { replace: true });
    }
  }, [task, requested, stage, current, id, search, navigate]);
  if (!task)
    return data.error ? (
      <Problem text={data.error} retry={data.reload} />
    ) : (
      <Loading />
    );
  const t = task;
  const ranked = rankingRows(t);
  const analysisRows = t.analysisVideos ?? ranked;
  const settlementPeriod = t.settlementAnalysis && rankingPeriod(t.settlementAnalysis);
  const pendingGmv = Boolean(t.settlementAnalysis && (t.gmvCoverage ? t.gmvCoverage.scope === "partial" : t.buyin.length < 10));
  const benchmarkScope = t.sourceReports?.benchmarks?.searchedProviders ?? [];
  const benchmarkWindow = t.sourceReports?.benchmarks?.benchmarkPublicationWindow;
  const spokenPoints = t.points.length > 0 && t.points.every((point) =>
    point.evidence?.some((item) => item.field === "transcript"));
  const analysisFailed = (stream.display?.action === "analyze" && stream.display.status === "error") ||
    t.flow?.waitReason === "analysis_retry";
  const access = requirements(t),
    at = stages.indexOf(stage);
  const viewState = stageViewState(
    stage,
    current,
    access,
    t.step === "complete",
  );
  const preview = viewState === "preview";
  const link = (s: Stage) => stageHref(id, s, search);
  const onVisit = () => {
    visits.current++;
    following.current = null;
    completedIntent.current = null;
    action.clear();
    setNotice("");
    setEdit(false);
  };
  const nav = {
    labels,
    stage,
    current,
    link,
    onVisit,
    access,
    complete: t.step === "complete",
    pendingGmv,
  };
  const intent = (): Intent => ({
    before: t,
    from: stage,
    visit: visits.current,
  });
  const startRun = (operation: RunAction, rankingMetric?: RankingMetric) => {
    if (preview) return;
    following.current = null;
    runIntent.current = intent();
    return stream.start(t, operation, rankingMetric);
  };
  const startCandidates = (count: number, benchmarkIds: string[]) => {
    if (preview) return;
    following.current = null;
    runIntent.current = intent();
    return stream.start(t, "generate", undefined, { benchmarkIds, candidateCount: count });
  };
  const startRewriteCandidate = (candidateId: string, reason: string) => {
    if (preview) return;
    following.current = null;
    runIntent.current = intent();
    return stream.start(t, "rewrite_candidate", undefined, { candidateId, candidateReason: reason });
  };
  const adoptScriptCandidate = (candidateId: string) => {
    if (preview) return;
    void action.run(async () => {
      const result = await research.adoptCandidate(t, candidateId);
      data.reload();
      navigate("/knowledge/scripts/" + encodeURIComponent(result.script.scriptId));
    });
  };
  const followRun = () => {
    following.current = visits.current;
    completedIntent.current = null;
    runIntent.current = null;
    setNotice("");
  };
  const continueRun = (next = t) => {
    followRun();
    return stream.start(next, "continue");
  };
  const autoRun = () => {
    followRun();
    return stream.start(t, "continue", undefined, undefined, true);
  };
  const write = can(session, "task.write");
  const busy = action.pending || stream.busy || data.pending;
  const backgroundSpeechBusy = stream.busy && stream.display?.action === "benchmark_speech";
  const reviewBusy = action.pending || data.pending || (stream.busy && !backgroundSpeechBusy);
  const persist = (work: Parameters<Save>[0], resume: boolean, runAfterSave?: RunAction) =>
    action.run(async () => {
      if (preview) return;
      const submitted = intent();
      setNotice("");
      const { continuedRun, ...next } = await work();
      data.setData(next);
      if (runAfterSave) {
        if (next.revision !== submitted.before.revision + 1) return;
        following.current = null;
        runIntent.current = { ...submitted, before: next };
        await stream.start(next, runAfterSave);
        return;
      }
      if (continuedRun || resume) {
        if (submitted.visit === visits.current) followRun();
        await resumeSavedResearch(
          next,
          continuedRun,
          stream.attach,
          stream.start,
        );
        return;
      }
      completedIntent.current = submitted;
      if (submitted.visit === visits.current) setNotice("已保存到本期研究。");
    });
  const save: Save = (work) => persist(work, false);
  const saveAndContinue: Save = (work) => persist(work, true);
  const permitted = write && !preview;
  const resumeAfterAuthorization = () =>
    action.run(async () => {
      const latest = await research.get(id);
      data.setData(latest);
      if (
        latest.step !== "buyin" ||
        (latest.flow?.status === "waiting" &&
          latest.flow.waitReason !== "authorization" &&
          latest.revision !== t.revision)
      ) {
        stream.retry();
        return;
      }
      await continueRun(latest);
    });
  const report = stage === "discovery" ? discoveryDetails.data ?? discoverySummary
    : stage === "buyin" || stage === "benchmarks" ? t.sourceReports?.[stage] : undefined;
  const importInfo = t.lastImport?.stage === stage ? t.lastImport : null;
  return (
    <>
      <Link className="back" to="/research">
        <ArrowLeft size={15} />
        研究记录
      </Link>
      <Problem text={data.error} retry={data.reload} />
      {data.pending && !stream.busy && <p className="hint" role="status">正在同步本期结果…</p>}
      <Header
        title={nameOf(t)}
        detail={[
          t.category || "待补充品类",
          "创建于 " + fmtDate(t.createdAt),
        ].join(" · ")}
        action={
          <div className="actions">
            <Source url={t.productUrl}>商品详情</Source>
            {write && !preview && (
              <button disabled={busy} onClick={() => setEdit(!edit)}>
                编辑商品
              </button>
            )}
          </div>
        }
      />
      {!t.productUrl && (
        <p className="hint">
          当前按商品名称检索。可在“编辑商品”中补充链接，用于核对同款和本商品的百应榜单。
        </p>
      )}
      {edit && !preview && (
        <form
          className="glass sheet editor"
          onSubmit={async (e) => {
            e.preventDefault();
            const f = new FormData(e.currentTarget);
            const continueAfterCategory =
              current === "analysis" &&
              t.points.length > 0 &&
              !t.category.trim() &&
              Boolean(value(f, "category"));
            await (continueAfterCategory ? saveAndContinue : save)(async () => {
              const n = await api.patch<Research>(researchPath(id), {
                ...(!t.productUrl && value(f, "url") ? { productUrl: value(f, "url") } : {}),
                productName: value(f, "name"),
                category: value(f, "category"),
                searchTerms: value(f, "searchTerms")
                  .split(/[，,、\n]/)
                  .map((term) => term.trim())
                  .filter(Boolean),
                ...(value(f, "promotion") ? { buyinPromotion: value(f, "promotion") } : {}),
                ...(value(f, "sku") ? { manualSku: value(f, "sku") } : {}),
                revision: t.revision,
              });
              setEdit(false);
              return n;
            });
          }}
        >
          <div className="form-grid">
            <Field label="商品名称">
              <input name="name" defaultValue={t.productName} maxLength={160} />
            </Field>
            {!t.productUrl && (
              <Field label="商品链接（选填）">
                <input name="url" type="url" maxLength={2000} pattern="https?://.+" placeholder="补充商品详情页链接" />
              </Field>
            )}
            <Field label="商品品类">
              <input name="category" defaultValue={t.category} maxLength={80} />
            </Field>
            <Field label="商品编号/SKU（商品页解析失败时填写）">
              <input name="sku" defaultValue={t.manualSku || ""} maxLength={32}
                placeholder="纯数字商品编号，如 3836533106383388880" />
            </Field>
            <Field label="百应商品推广地址或编号（找不到本商品页时填写）">
              <input name="promotion" defaultValue={t.buyinPromotionId || ""} maxLength={2000}
                placeholder="粘贴百应商品决策页 URL 或数字推广编号" />
            </Field>
            <Field label="补充检索词（最多四个，用逗号分隔）">
              <input
                name="searchTerms"
                defaultValue={t.searchTerms?.join("，") || ""}
                maxLength={244}
              />
            </Field>
          </div>
          <button disabled={action.pending}>保存商品资料</button>
        </form>
      )}
      <ContinuousResearch
        task={t}
        current={current}
        view={stage}
        liveStage={
          stream.display?.action === "continue" && stream.busy
            ? stream.display.workflowStage
            : undefined
        }
        running={stream.display?.action === "continue" && stream.busy}
        busy={busy}
        write={write && can(session, "script.create")}
        sourceStatus={buyinStatus}
        manageBuyin={can(session, "user.manage")}
        continueTask={() => void continueRun(t)}
        autoRun={() => void autoRun()}
        link={link}
        visit={onVisit}
      />
      <StageNavigation {...nav} />
      <StagePager {...nav} />
      <LiveProgress state={stream} stage={stage} />
      <section className="sheet glass workflow-sheet">
        <div className="section-head">
          <div>
            <h2>{labels[stage]}</h2>
            <p>{stageDetails[at]}</p>
          </div>
          <span className="pill">
            第 {at + 1} 步 ·{" "}
            {stage === "buyin" && pendingGmv
              ? "GMV 待核验"
              : preview
              ? "只读预览"
              : viewState === "complete"
                ? "已完成"
                : "当前待办"}
          </span>
        </div>
        <Problem text={action.error} retry={data.reload} />
        {notice && !action.error && (
          <p className="success" role="status">
            {notice}
          </p>
        )}
        {preview && (
          <div className="stage-route-note" role="status">
            <b>执行前还需完成</b>
            <p>
              {access[stage].ready
                ? access[stages[stages.indexOf(current) + 1]].reason
                : access[stage].reason}
            </p>
            {stage !== "analysis" && current === "buyin" && (
              <small>{rankingsProgress(t)}</small>
            )}
          </div>
        )}
        {stage === "discovery" && (
          <>
            <div className="stat-strip">
              <div>
                <small>已核验视频总量</small>
                <b>
                  {number(t.discovery.total)}
                  <em>条</em>
                </b>
              </div>
              <div>
                <small>全量高赞占比（点赞 ≥ 5,000）</small>
                <b>
                  {t.discovery.total
                    ? (100 * t.discovery.highRatio).toFixed(1) + "%"
                    : "—"}
                </b>
              </div>
              <div>
                <small>全量高赞视频</small>
                <b>
                  {number(t.discovery.highLikes)}
                  <em>条</em>
                </b>
              </div>
            </div>
            {(!needsDiscovery || discoveryDetails.data) && <CartCheck
              task={{ ...t, sourceReports: { ...t.sourceReports, discovery: report } }}
              write={permitted}
              busy={busy}
              check={() => startRun("carts")}
            />}
            {needsDiscovery && !discoveryDetails.data && (discoveryDetails.error
              ? <Problem text={discoveryDetails.error} retry={discoveryDetails.reload} /> : <Loading />)}
            {report && (!needsDiscovery || discoveryDetails.data) && (
              <SourceReport
                report={report}
                confirmed={t.discovery.total}
                busy={busy}
                error={action.error}
                saveFormat={
                  permitted
                    ? async (url, format) => {
                        await save(() =>
                          research.confirmDiscoveryFormat(t, url, format),
                        );
                      }
                    : undefined
                }
              />
            )}
            <p className="hint">
              统计窗口为 {t.windowStart || "近三个月"} 至{" "}
              {t.windowEnd || "任务创建日"}。
              每类高赞占比按该类全部已核验带货视频计算。
            </p>
            {(showingVerifiedFormats || showingLeadFormats) && displayedFormats ? (
              <>
                <table>
                  <thead>
                    <tr>
                      <th>视频形式</th>
                      <th>{showingVerifiedFormats ? "已核验" : "线索数"}</th>
                      {showingVerifiedFormats && <th>点赞 ≥ 5,000</th>}
                      {showingVerifiedFormats && <th>类内占比</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(displayedFormats).map(
                      ([format, row]) => (
                        <tr key={format}>
                          <td>{format}</td>
                          <td>{row.total}</td>
                          {showingVerifiedFormats && <td>{row.high}</td>}
                          {showingVerifiedFormats && (
                            <td>
                              {row.ratio === null
                                ? "—"
                                : (row.ratio * 100).toFixed(1) + "%"}
                            </td>
                          )}
                        </tr>
                      ),
                    )}
                  </tbody>
                </table>
                <p>
                  {showingVerifiedFormats
                    ? t.discovery.recommendedFormats?.length
                      ? "建议拍摄形式（类内占比最高）：" +
                        t.discovery.recommendedFormats.join("、")
                      : "全量已核验视频中尚无点赞达到 5,000 的视频。"
                    : "以上为已找到、尚未完成形式核验的视频线索分布；核验后会按已核验视频重新计算。"}
                </p>
              </>
            ) : (
              t.discovery.total > 0 && (
                <Suspense fallback={<Loading />}>
                  <FormatChart counts={t.discovery.counts} />
                </Suspense>
              )
            )}
            <SampleQuota task={t} />
          </>
        )}
        {stage === "buyin" && preview && <BuyinRankings task={t} />}
        {stage === "buyin" && !preview && (
          <BuyinStage
            refreshTask={data.reload}
            task={t}
            admin={can(session, "user.manage")}
            write={permitted}
            busy={busy}
            save={t.settlementAnalysis ? save : saveAndContinue}
            sourceState={setBuyinStatus}
            sourceRestored={
              permitted && current === "buyin"
                ? resumeAfterAuthorization
                : undefined
            }
            collect={(metric) => startRun("buyin", metric)}
          />
        )}
        {(stage === "buyin" && t.settlementPreview && (current === "buyin" || t.settlementPreview.status === "ready") ||
          stage === "analysis" && preview && t.settlementPreview?.status === "ready") && (
          <SettlementPreview task={t} busy={busy} write={permitted && current === "buyin"} save={save} />
        )}
        {stage === "analysis" && (
          <>
            {(t.gmvCoverage || t.analysisBasis || ranked.length === 10) && (
              <p className="hint">
                本次卖点分析依据 · {t.settlementAnalysis
                  ? `同商品结算榜 · ${analysisRows.length} 条作品原文${settlementPeriod ? ` · ${settlementPeriod}` : ""}`
                  : t.analysisVideos ? "采样与百应记录中已获得的视频原文" : rankingNames[basis(t)]}
              </p>
            )}
            {t.douyinRead?.message && <p className="hint">{t.douyinRead.message}</p>}
            {spokenPoints ? (
              <div className="point-list">
                <p className="hint">
                  主卖点优先取至少两条独立视频最先讲到的卖点。副卖点按跨视频覆盖数和提及顺位排序。
                </p>
                {t.analysisIndependentTotal != null && analysisRows.length > t.analysisIndependentTotal && (
                  <p className="hint">{analysisRows.length} 条作品对应 {t.analysisIndependentTotal} 份独立素材。
                    {t.points[0].independentTotal == null ? "此处保留历史分析结果。" : "卖点排序按独立素材计算。"}
                  </p>
                )}
                {t.points[0].firstMentionConsensus === false && (
                  <p className="hint">本榜首讲角度尚未形成共识，当前主卖点候选按口播覆盖数列出。</p>
                )}
                {t.points.length < 3 && (
                  <p className="hint">
                    现有原话支持 1 个主卖点、{t.points.length - 1} 个辅助卖点。
                    生成脚本前，还需补充原文以确认 {3 - t.points.length}{" "}
                    个卖点。
                  </p>
                )}
                {t.points.map((p, i) => (
                  <details className="point" key={p.label} open={i === 0}>
                    <summary>
                      <span className="pill">
                        {i === 0 ? "主卖点" : "副卖点 " + i}
                      </span>
                      <span className="point-title">
                        <strong>{p.label}</strong>
                        {typeof p.primaryMentions === "number" &&
                          typeof p.secondaryMentions === "number" && (
                            <small>
                              重点讲述 {p.primaryMentions} 条视频 · 仅次要提及{" "}
                              {p.secondaryMentions} 条视频
                            </small>
                          )}
                      </span>
                      <ChevronRight size={16} />
                    </summary>
                    <p>
                      {p.videoCount == null || p.coverageRatio == null ? (
                        <>历史得分 {number(p.score)}</>
                      ) : (
                        <>
                          覆盖 {p.videoCount}/{p.coverageTotal ?? 10} 条（
                          {Math.round(p.coverageRatio * 100)}%） ·{" "}
                          {p.firstMentionCount} 条最先讲
                          {p.averageMentionOrder != null && (
                            <>
                              {" "}
                              · 平均首次顺位{" "}
                              {Number(p.averageMentionOrder.toFixed(1))}
                            </>
                          )}
                        </>
                      )}
                    </p>
                    {p.independentTotal != null && p.independentVideoCount != null && p.independentTotal < (p.coverageTotal ?? ranked.length) && (
                      <p className="hint">独立素材覆盖 {p.independentVideoCount}/{p.independentTotal} 份 · {p.independentFirstMentionCount} 份最先讲</p>
                    )}
                    {typeof p.primaryEvidenceCount === "number" &&
                      typeof p.secondaryEvidenceCount === "number" && (
                        <p className="hint">
                          原文句次 · 重点 {p.primaryEvidenceCount} 次 · 次要{" "}
                          {p.secondaryEvidenceCount}{" "}
                          次。
                        </p>
                      )}
                    <SellingPointWriting brief={p.writingBrief} />
                    {p.evidence.map((e, j) => e.field === "transcript" && (
                      <blockquote key={j}>
                        {e.quote}
                        <footer>
                          {e.field && (
                            <small>
                              口播原句
                              {p.writingBrief?.evidenceIndexes.includes(j) && " · 写稿依据"}
                              {e.emphasis === "primary"
                                ? " · 重点提及"
                                : e.emphasis === "secondary"
                                  ? " · 次要提及"
                                  : ""}
                              {typeof e.quoteStart === "number" &&
                                " · 原文第 " + (e.quoteStart + 1) + " 字起"}
                              　
                            </small>
                          )}
                          <RankedCitation row={analysisRows.find((v) => v.id === e.videoId)} />
                        </footer>
                        {e.sliceIndex != null && analysisRows.filter((v) => v.id === e.videoId).map((v) => (
                          <SpeechSlices key={v.id} taskId={t.id} video={v} index={e.sliceIndex} />
                        ))}
                      </blockquote>
                    ))}
                  </details>
                ))}
              </div>
            ) : (
              <Empty title="等待口播卖点分析">
                查看本次研究的视频原文、卖点覆盖率和可回看的原句切片。
              </Empty>
            )}
            {pendingGmv && (
              <p className="hint">
                {rankingsProgress(t)}。<Link to={link("buyin")} onClick={onVisit}>核验真实 GMV</Link>
              </p>
            )}
            {!t.settlementAnalysis && !t.gmvCoverage && ranked.length !== 10 && (
              <p className="hint">
                {rankingsProgress(t)}。
                <Link to={link("buyin")} onClick={onVisit}>
                  回到第 2 步补齐排名后重新分析
                </Link>
              </p>
            )}
            <SpeechRecovery rows={analysisRows} />
            {analysisRows.length > 0 && <AnalysisOriginals task={t} save={save} busy={busy} />}
            {(permitted || !t.settlementAnalysis) && (
              <button
                disabled={busy || !permitted || (!t.settlementAnalysis && !t.gmvCoverage && ranked.length !== 10)}
                onClick={() => startRun("analyze")}
              >
                <Fingerprint size={16} />
                {busy ? "处理中…" : analysisFailed ? "重试卖点分析" : t.settlementAnalysis ? "重新分析卖点" : "提取口播并分析卖点"}
              </button>
            )}
          </>
        )}
        {stage === "benchmarks" && (
          <>
            <div className="search-query">
              <Search size={17} />
              <b>{t.query || "请先补充品类并完成卖点分析"}</b>
            </div>
            <div className="benchmark-query-context">
              <small>原商品链接</small>
              <Source url={t.resolvedProductUrl || t.productUrl}>{t.resolvedProductUrl || t.productUrl}</Source>
              <small>主卖点</small>
              <span>{t.points[0]?.label || "待分析"}</span>
              <small>商品品类</small>
              <span>{t.category || "待补充"}</span>
            </div>
            {t.query && (
              <div className="sources">
                <h3>本轮对标搜索词</h3>
                {(t.searchQueries ?? [t.query]).map((q) => (
                  <span className="pill" key={q}>
                    {q}
                  </span>
                ))}
                <p className="hint">
                  按作品发布时间筛选最近 90 天。可查看每条候选命中的搜索词和依据。
                </p>
                {benchmarkWindow && (
                  <p className="hint">最近一次搜索的作品发布时间 · {benchmarkWindow.start} 至 {benchmarkWindow.end}（上海时间）</p>
                )}
                <p className="hint">{benchmarkScope.length ? `已返回搜索回执的来源 · ${benchmarkScope.join("、")}` : "本次暂无可核实的搜索范围回执。"}</p>
              </div>
            )}
            {
              <ImportPanel
                stage={stage}
                task={t}
                save={saveAndContinue}
                busy={busy}
                available={permitted}
                collect={() => startRun(stage)}
              />
            }
            <BenchmarkRoundActions
              key={t.rejectedBenchmarkRounds?.length ?? 0}
              task={t}
              busy={busy}
              canRestart={permitted && can(session, "task.judge")}
              restart={(reason, searchQueries) => persist(
                () => research.act(t, "benchmarks/reject-round", { reason, searchQueries }), false, "benchmarks",
              )}
            />
            {backgroundSpeechBusy && (
              <p className="hint" role="status">
                正在后台提取对标口播，可以先人工筛选；确认保留时会停止未完成的提取。
              </p>
            )}
            <Review
              key={JSON.stringify([t.query, t.rejectedBenchmarkRounds?.length])}
              task={t}
              save={save}
              saveSelection={saveAndContinue}
              busy={reviewBusy}
              write={!preview && can(session, "task.judge")}
              editSource={permitted}
              error={action.error}
              checkCarts={() => startRun("benchmark_carts")}
              findLinked={() => startRun("benchmark_linked")}
            />
          </>
        )}
        {(stage === "buyin" && ranked.length > 0 || stage === "benchmarks" && t.benchmarks.length > 0 ||
          stage === "script" && t.acceptedIds.length > 0) && permitted && (
          <div className="actions">
            <button type="button" disabled={busy} onClick={() =>
              startRun(stage === "buyin" ? "buyin_speech" : "benchmark_speech")}>
              提取视频原文及逐句切片
            </button>
          </div>
        )}
        {stage === "script" && (
          <GenerationControls
            task={t}
            session={session}
            busy={busy}
            save={save}
            stageReady={!preview}
            analysisHref={link("analysis")}
            benchmarksHref={link("benchmarks")}
            generateCandidates={(count, benchmarkIds) => void startCandidates(count, benchmarkIds)}
            rewriteCandidate={(candidateId, reason) => void startRewriteCandidate(candidateId, reason)}
            adoptCandidate={(candidateId) => adoptScriptCandidate(candidateId)}
          />
        )}
        {stage === "discovery" && (
          <ImportPanel
            key={stage}
            stage={stage}
            task={t}
            save={saveAndContinue}
            busy={busy}
            available={permitted}
            collect={() => startRun(stage)}
          />
        )}
        {report && (stage === "buyin" || stage === "benchmarks") && (
          <SourceReport
            key={stage}
            report={report}
            saved={{ taskId: id, stage, revision: t.revision }}
            candidates={
              stage === "benchmarks"
                ? t.benchmarks
                : [...t.buyin, ...(t.settlement || [])]
            }
          />
        )}
        {importInfo?.method?.startsWith("import") && (
          <p className="hint">
            最近导入 {importInfo.received} 条记录，核验后有效{" "}
            {importInfo.distinctEligible} 条，排除 {importInfo.excluded} 条。{" "}
            <Source url={importInfo.sourceUrl}>导入来源</Source>
          </p>
        )}
        <Worksheets stage={stage} />
      </section>
    </>
  );
}
