import { ArrowLeft, ArrowRight } from "lucide-react";
import { Link } from "../core/router";
import { stageLabels, type Stage, type StageAccess } from "./researchApi";
import { stages, stageViewState } from "./stageAccess";

const sheets: Record<Stage, [string, string][]> = {
  discovery: [["sampling", "视频采样表"]],
  buyin: [["gmv-quotes", "GMV 与引文表"]],
  analysis: [["gmv-quotes", "GMV 与引文表"]],
  benchmarks: [
    ["search-receipts", "搜索回执表"],
    ["benchmark-decisions", "对标筛选表"],
  ],
  script: [["script-feedback", "脚本反馈表"]],
};
export function Worksheets({ stage }: { stage: Stage }) {
  return (
    <div className="worksheet-links">
      <small>运营工作表</small>
      {sheets[stage].map(([id, label]) => (
        <a download href={"/api/research/worksheets/" + id + ".csv"} key={id}>
          {label}（CSV）
        </a>
      ))}
    </div>
  );
}

type NavProps = {
  labels?: typeof stageLabels;
  stage: Stage;
  current: Stage;
  link: (s: Stage) => string;
  onVisit: () => void;
  access: Record<Stage, StageAccess>;
  complete: boolean;
  pendingGmv?: boolean;
};
export function StageNavigation({
  labels = stageLabels,
  stage,
  current,
  link,
  onVisit,
  access,
  complete,
  pendingGmv,
}: NavProps) {
  return (
    <nav className="phase-nav glass" aria-label="研究环节">
      {stages.map((s, i) => {
        const title = i + 1 + ". " + labels[s];
        const state = stageViewState(s, current, access, complete);
        return (
          <Link
            key={s}
            className={"phase" + (s === stage ? " active" : "")}
            current={s === stage ? "page" : undefined}
            title={state === "preview" ? access[s].reason : undefined}
            to={link(s)}
            onClick={onVisit}
          >
            <span>{title}</span>
            <small>
              {s === "buyin" && pendingGmv
                ? "GMV 待核验"
                : state === "preview"
                ? "可预览 · 待前置"
                : state === "complete"
                  ? "已完成 · 可回看"
                  : "当前待办"}
            </small>
          </Link>
        );
      })}
    </nav>
  );
}
export function StagePager({
  labels = stageLabels,
  stage,
  current,
  link,
  onVisit,
  complete,
}: NavProps) {
  const i = stages.indexOf(stage),
    previous = stages[i - 1],
    next = stages[i + 1];
  return (
    <nav className="stage-pager" aria-label="环节操作">
      {previous && (
        <Link className="button" to={link(previous)} onClick={onVisit}>
          <ArrowLeft size={15} />
          查看第 {i} 步 · {labels[previous]}
        </Link>
      )}
      {next && (
        <Link
          className={i < stages.indexOf(current) ? "button primary" : "button"}
          to={link(next)}
          onClick={onVisit}
        >
          {i < stages.indexOf(current) ? "继续到" : "预览"}第 {i + 2} 步 ·{" "}
          {labels[next]}
          <ArrowRight size={15} />
        </Link>
      )}
      {complete && stage === "script" && (
        <Link className="button" to="/knowledge/scripts">
          查看脚本库
          <ArrowRight size={15} />
        </Link>
      )}
    </nav>
  );
}
