import type { Research, Stage, StageAccess, Step } from "./researchApi";
import { rankingsProgress } from "./buyinRankings.ts";
import { stageLabels } from "./stageLabels.ts";

export const stages = [
  "discovery",
  "buyin",
  "analysis",
  "benchmarks",
  "script",
] as const;
export function viewStage(requested: string | null, step: Step): Stage {
  return (
    stages.find((s) => s === requested) ??
    (step === "complete" ? "script" : step)
  );
}
export function stageHref(id: string, stage: Stage, existing: URLSearchParams) {
  const query = new URLSearchParams(existing);
  query.set("stage", stage);
  return "/research/" + encodeURIComponent(id) + "?" + query.toString();
}
export function requirements(task: Research): Record<Stage, StageAccess> {
  const open: StageAccess = { ready: true, reason: "", nextRequired: null };
  const missing = (reason: string, nextRequired: Stage): StageAccess => ({
    ready: false,
    reason,
    nextRequired,
  });
  const report = task.sourceReports?.discovery;
  const cleanReport =
    (report?.sourceUrl || report?.successfulSourceUrl) &&
    (report.importedAt ||
      report.searchSucceeded ||
      (report.searchSucceeded == null &&
        report.collectedAt &&
        report.warnings?.length === 0));
  const collected =
    !!report?.leads?.length ||
    cleanReport ||
    (task.lastImport?.stage === "discovery" && task.lastImport.received > 0) ||
    task.discovery.total > 0 ||
    task.discovery.ready ||
    task.buyin.length > 0 ||
    Boolean(task.settlement?.length) ||
    task.points.length > 0;
  const buyin = collected
    ? open
    : missing(
        "先完成一次全网采样或导入来源记录，随后可读取本商品的百应排名。",
        "discovery",
      );
  const analysis =
    task.buyin.length === 10 ||
    Boolean(task.gmvCoverage) ||
    task.settlement?.length === 10 ||
    task.points.length > 0
      ? open
      : missing(
          rankingsProgress(task) + "。请先补齐其中一份榜单的十条同商品视频及原文。",
          "buyin",
        );
  const benchmarks =
    task.points.length && task.category?.trim()
      ? open
      : missing(
          task.points.length
            ? "请补充商品品类以组成全网对标搜索词。"
            : "请先从百应前十视频提炼商品卖点。",
          "analysis",
        );
  const script =
    task.reviewed && task.acceptedIds.length
      ? open
      : missing("先在「" + stageLabels.benchmarks + "」中人工确认至少一条采用的视频。", "benchmarks");
  const defaults = { discovery: open, buyin, analysis, benchmarks, script };
  const reached = task.step === "complete" ? 4 : stages.indexOf(task.step);
  for (let i = 0; i <= reached; i++) defaults[stages[i]] = open;
  return { ...defaults, ...task.stageAccess };
}

export function frontier(access: Record<Stage, StageAccess>): Stage {
  const firstLocked = stages.findIndex((s) => !access[s].ready);
  return stages[
    firstLocked === -1 ? stages.length - 1 : Math.max(0, firstLocked - 1)
  ];
}
export function stageViewState(
  stage: Stage,
  current: Stage,
  access: Record<Stage, StageAccess>,
  complete: boolean,
) {
  if (!access[stage].ready || stages.indexOf(stage) > stages.indexOf(current))
    return "preview";
  if (complete || stages.indexOf(stage) < stages.indexOf(current))
    return "complete";
  return "current";
}
export function nextAfterSuccess(
  before: Research,
  after: Research,
  from: Stage,
) {
  const previous = frontier(requirements(before)),
    current = frontier(requirements(after));
  const n = stages.indexOf(previous);
  return from === previous && stages.indexOf(current) > n
    ? stages[n + 1]
    : null;
}
