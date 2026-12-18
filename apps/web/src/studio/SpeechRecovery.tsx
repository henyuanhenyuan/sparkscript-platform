import type { RankedVideo } from "./researchApi";
import { publicWorkUrl } from "./buyinRankings";
import { Source } from "./shared";

export function SpeechRecovery({ rows }: { rows: RankedVideo[] }) {
  const pending = rows.filter(row => !row.transcript?.trim() && row.speech?.status !== "no_speech");
  if (!pending.length) return null;
  const missingLinks = pending.filter(row => !publicWorkUrl(row)).length;
  const failed = pending.filter(row => publicWorkUrl(row) && row.speech?.status === "error").length;
  return (
    <div className="hint">
      <p role="status">
        已有口播原文 {rows.filter(row => row.transcript?.trim()).length}/{rows.length} 条
        {missingLinks > 0 && ` · 待核实作品链接 ${missingLinks} 条`}
        {failed > 0 && ` · 提取失败 ${failed} 条`}
      </p>
      {missingLinks > 0 && <p>请先在<b>第 2 步</b>百应区域连接（或打开）百应窗口，保持本商品榜单页打开，再回来点「提取口播并分析卖点」。</p>}
      <details>
        <summary>查看未完成的作品与原因</summary>
        <ol>{pending.map(row => (
          <li key={row.id}>
            <b>{row.title}</b>
            <p>{!publicWorkUrl(row) ? "作品链接尚待核实，尚未提取口播。" : row.speech?.message || "口播原文待提取。"}</p>
            <Source url={publicWorkUrl(row) || row.sourceUrl}>{publicWorkUrl(row) ? "查看作品" : "查看官方榜单"}</Source>
          </li>
        ))}</ol>
      </details>
    </div>
  );
}
