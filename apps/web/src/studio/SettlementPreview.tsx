import { ImportPanel, type Save } from "./SourceVideos";
import { rankingPeriod } from "./buyinRankings";
import { research, type Research } from "./researchApi";
import { Problem, Source } from "./shared";
import { SellingPointWriting } from "./SellingPointWriting";

export function SettlementPreview({ task, busy, write, save }: {
  task: Research;
  busy: boolean;
  write: boolean;
  save: Save;
}) {
  const preview = task.settlementPreview;
  if (!preview) return null;
  const period = rankingPeriod(preview);

  return (
    <section className="buyin-rankings" id="settlement-preview" aria-label="同商品结算榜卖点预研">
      <h3>同商品结算榜卖点预研</h3>
      <p className="hint">使用结算榜中 3 至 4 条有原文的作品先提炼卖点。真实 GMV 继续单独核验。</p>
      {preview.boardCount > 0 && (
        <p className="hint">
          结算榜 {preview.boardCount} 条，已选 {preview.samples.length} 条{period && ` · ${period}`}{" "}
          <Source url={preview.sourceUrl}>查看榜单来源</Source>
        </p>
      )}
      {preview.status === "waiting" && (
        <p role="status" className="hint">
          {preview.boardCount ? "请补齐至少 3 条不同作品的链接和口播原文。" : "请导入已获授权的同商品结算榜。"}
        </p>
      )}
      {preview.samples.length > 0 && (
        <ul>
          {preview.samples.map((row) => (
            <li key={row.id}>
              结算第 {row.settlementRank} 名 · <Source url={row.url ?? undefined}>{row.title}</Source>
            </li>
          ))}
        </ul>
      )}
      <div className="point-list">
        {preview.points.map((point, index) => (
          <details className="point" key={point.label} open={index === 0}>
            <summary>{index === 0 ? "主卖点候选" : "辅助卖点"} · {point.label}</summary>
            <SellingPointWriting brief={point.writingBrief} />
            <ul>
              {point.evidence.map((item, idx) => (idx < 4 || point.writingBrief?.evidenceIndexes.includes(idx)) && (
                <li key={`${item.videoId}-${item.quoteStart ?? idx}`}>
                  「{item.quote}」 <Source url={item.videoUrl}>原片</Source>
                  {point.writingBrief?.evidenceIndexes.includes(idx) && <small> · 写稿依据</small>}
                </li>
              ))}
            </ul>
          </details>
        ))}
      </div>
      <Problem text={preview.error} />
      {write && preview.status === "available" && (
        <button type="button" disabled={busy} onClick={() => save(() => research.act(task, "settlement-preview"))}>
          分析已保存的结算榜作品
        </button>
      )}
      {write && <ImportPanel stage="buyin" board="settlement" task={task} save={save} available busy={busy} />}
    </section>
  );
}
