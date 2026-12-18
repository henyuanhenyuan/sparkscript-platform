import { useEffect } from "react";
import { api } from "../core/api";
import type { BuyinSource } from "./buyinAuthorization";
import { rankingNames, rankingRows, type RankingMetric } from "./buyinRankings";
import { savedBoardProgress } from "./buyinHandoff";
import { researchPath, type Research } from "./researchApi";
import { ImportPanel, type Save } from "./SourceVideos";
import { Problem, useLoad } from "./shared";

export function BuyinBoardActions({
  task,
  metric,
  sourceRevision,
  busy,
  write,
  save,
  collect,
  prepare,
  automatic = false,
  readFailure,
}: {
  task: Research;
  metric: RankingMetric;
  sourceRevision: string;
  busy: boolean;
  write: boolean;
  save: Save;
  collect: (metric: RankingMetric) => void;
  prepare?: () => void;
  automatic?: boolean;
  readFailure?: string;
}) {
  const check = useLoad(
    JSON.stringify([task.id, task.revision, metric, sourceRevision]),
    (signal) =>
      api.get<BuyinSource>(
        researchPath(task.id) + "/buyin-source?rankingMetric=" + metric,
        signal,
      ),
  );
  useEffect(() => {
    window.addEventListener("focus", check.reload);
    return () => window.removeEventListener("focus", check.reload);
  }, [check.reload]);
  const ready =
    check.data?.ready === true &&
    (!check.data.rankingMetric || check.data.rankingMetric === metric);
  const rows = rankingRows(task, metric);
  const count = rows.length;
  const sourceInfo = (
    <>
      <p className="hint" role="status">
        {rankingNames[metric]} ·{" "}
        {ready ? "可读取。" + check.data?.reason
          : readFailure || (check.data
            ? automatic ? "等待读取本商品榜单。" : "当前来源待补。" + check.data.reason
            : check.error ? "暂时无法核实本榜来源。" : "正在核对本榜来源…")}
      </p>
      {!ready && check.data && !readFailure && (
        <p className="hint">
          {automatic
            ? "点击「读取本榜」会自动核对并保存本商品近30天的 GMV 前十。百应需要重新授权时，扫码后会继续读取。"
            : prepare
            ? "点击“读取本榜”，将核对当前商品、统计区间和所选榜单，再读取视频排名。"
            : metric === "gmv"
            ? "可导入获授权的同商品逐视频成交金额明细，按精确成交 GMV 排名。"
            : "可导入本商品近30天结算金额降序的官方视频榜，保留原始档位和作品链接。"}
        </p>
      )}
      <Problem text={check.error} retry={check.reload} />
    </>
  );
  return (
    <>
      {count ? (
        <>
          <p role="status">{savedBoardProgress(rankingNames[metric], count, rows.some(row => row.evidenceType === "official_report_row"))}</p>
          <details className="disclosure">
            <summary>查看本榜自动读取条件</summary>
            {sourceInfo}
          </details>
        </>
      ) : sourceInfo}
      <ImportPanel
        stage="buyin"
        board={metric}
        task={task}
        save={save}
        busy={busy}
        available={write}
        collectReady={ready || Boolean(prepare)}
        preferImport={!ready && !automatic}
        collect={() => {
          if (ready) collect(metric);
          else prepare?.();
        }}
      />
    </>
  );
}
