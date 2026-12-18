import { ArrowRight, LoaderCircle } from "lucide-react";
import { Link } from "../core/router";
import { generationState } from "./generationState";
import { stageLabels, type Research, type Stage } from "./researchApi";
import { stages } from "./stageAccess";
import { buyinHandoff, type BuyinAvailability } from "./buyinHandoff";
import { requestBuyinAuthorization } from "./buyinAuthorization";

export function ContinuousResearch({
  task,
  current,
  view,
  liveStage,
  running,
  busy,
  write,
  sourceStatus,
  manageBuyin,
  continueTask,
  autoRun,
  link,
  visit,
}: {
  task: Research;
  current: Stage;
  view: Stage;
  liveStage?: Stage;
  running: boolean;
  busy: boolean;
  write: boolean;
  sourceStatus: BuyinAvailability;
  manageBuyin: boolean;
  continueTask: () => void;
  autoRun?: () => void;
  link: (s: Stage) => string;
  visit: () => void;
}) {
  const flow = task.flow,
    active = liveStage ?? current;
  const completed = task.step === "complete";
  const settlement = current === "buyin" ? task.settlementPreview : undefined;
  const canContinueWithSettlement = settlement?.status === "ready" || settlement?.status === "available";
  const needsBoard = sourceStatus === "remoteMissingRanking" && settlement?.status === "waiting";
  const waitingForScan = current === "buyin" && !canContinueWithSettlement && sourceStatus === "remoteScan";
  const readingBuyin = current === "buyin" && !canContinueWithSettlement && sourceStatus === "remoteReading";
  const needsBuyin = current === "buyin" && !canContinueWithSettlement &&
    (needsBoard || !["ready", "remoteReady", "remoteMissingRanking"].includes(sourceStatus));
  const executing = running || readingBuyin;
  const needsReview =
    current === "benchmarks" &&
    (task.batchPresented || task.benchmarks.length >= task.candidateCount ||
      (!task.batchPresented && task.benchmarks.length > 0)) &&
    !task.reviewed;
  const needsCategory =
    current === "analysis" && task.points.length > 0 && !task.category.trim();
  const prepare = current === "script" && !completed;
  const draft = prepare ? generationState(task) : undefined;
  const prepareReady = prepare && draft?.ready;
  const waits =
    needsBuyin || needsReview || needsCategory || (prepare && !prepareReady);
  const analysisFailure = flow?.status === "waiting" && flow.stage === current &&
    (flow.waitReason === "analysis_retry" || flow.waitReason === "settlement_preview") ? flow.reason : undefined;
  const reason = completed
    ? "本期脚本已入库，可逐稿查看和审核。"
    : running && !waitingForScan && !readingBuyin
      ? "工作台会继续执行，直到需要人工操作。"
      : analysisFailure || (canContinueWithSettlement
        ? settlement.status === "ready"
          ? "结算榜卖点和原话已核对。继续可进入第 3 步，真实 GMV 可单独核验。"
          : "同商品结算榜和视频原文已保存。继续可提炼卖点，真实 GMV 可单独核验。"
      : needsBoard
        ? settlement.boardCount
          ? "已保存同商品结算榜，至少需要 3 条不同作品的链接和口播原文才能继续分析。"
          : "本次未取得本商品的官方 GMV 或结算榜。可导入本商品的结算榜开始卖点分析。"
      : current === "buyin"
        ? buyinHandoff(
            task.buyin.length,
            sourceStatus,
            manageBuyin,
            view === current,
            task.settlement?.length,
            task.settlement?.some(row => row.evidenceType === "official_report_row"),
          )
        : needsCategory
          ? "请点击“编辑商品”补充品类，再继续检索对标。"
          : needsReview
            ? "请在下方选择本期采用的对标视频，并确认保留。"
            : prepareReady
              ? "创作资料已备齐，可在本环节点击「生成脚本」。"
              : prepare
                ? "本期还有创作资料待确认，可在本环节点击「生成脚本」定位缺项。"
                : flow?.reason ||
                  "系统将依次完成采样、读取百应排名、分析卖点、检索对标，并在需要你筛选时停下。");
  const title = completed
    ? "研究已完成"
    : waitingForScan
      ? "等待百应授权"
      : executing
        ? "任务正在执行"
        : canContinueWithSettlement
          ? "可以继续"
        : waits || flow?.status === "waiting"
          ? "等待处理"
          : "本期研究进度";
  return (
    <section
      id="task-continuation"
      className="continuous-task glass"
      aria-label="任务连续执行"
    >
      <div>
        <small>{title}</small>
        <h2>
          第 {stages.indexOf(active) + 1} 步 · {stageLabels[active]}
        </h2>
        <p role="status">{reason}</p>
      </div>
      <div className="actions">
        {executing && !waitingForScan && (
          <span className="pill">
            <LoaderCircle className="spin" size={14} />
            执行中
          </span>
        )}
        {view !== current && (
          <Link to={link(current)} className="button primary" onClick={visit}>
            返回{completed ? "已完成研究" : "当前待办"} · 第{" "}
            {stages.indexOf(current) + 1} 步
            <ArrowRight size={15} />
          </Link>
        )}
        {view === current && waitingForScan && manageBuyin && (
          <button className="primary" type="button" onClick={requestBuyinAuthorization}>
            扫码授权百应
          </button>
        )}
        {view === current && !completed && !executing && write && autoRun && (
          <button className="primary" type="button" disabled={busy} onClick={autoRun}>
            自动完成至脚本候选
          </button>
        )}
        {view === current && needsBoard && !executing && (
          <a className="button primary" href="#settlement-preview">
            查看结算榜入口
            <ArrowRight size={15} />
          </a>
        )}
        {view === current &&
          !executing &&
          !completed &&
          write &&
          !prepare &&
          !waits && (
            <button
              className="primary"
              disabled={busy}
              onClick={continueTask}
            >
              继续本任务
              <ArrowRight size={15} />
            </button>
          )}
      </div>
    </section>
  );
}
