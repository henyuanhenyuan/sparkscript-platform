import { useState, type ReactNode } from "react";
import {
  basis,
  exactGmvCents,
  rankingLinkProgress,
  publicWorkUrl,
  rankingNames,
  rankingPeriod,
  rankingRows,
  yuanText,
  type RankingMetric,
} from "./buyinRankings";
import type { RankedVideo, Research } from "./researchApi";
import { Source } from "./shared";
import { ProductCards } from "./ProductCards";
import { SpeechSlices } from "./SpeechSlices";

export function RankedCitation({ row }: { row?: RankedVideo }) {
  if (!row) return null;
  const workUrl = publicWorkUrl(row);
  return workUrl ? (
    <Source url={workUrl}>{row.title}</Source>
  ) : (
    <>{row.title} · 作品链接待补　<Source url={row.sourceUrl}>官方榜单来源</Source></>
  );
}

export function BuyinRankings({
  task,
  initialMetric,
  actions,
}: {
  task: Research;
  initialMetric?: RankingMetric;
  actions?: (metric: RankingMetric) => ReactNode;
}) {
  const [selection, setSelection] = useState<RankingMetric>();
  const metric = selection ?? initialMetric ?? basis(task);
  const rows = rankingRows(task, metric);
  const linkProgress = rankingLinkProgress(rows);
  const known = rows.map(exactGmvCents).filter((c): c is bigint => c !== null);
  const total = known.reduce((sum, c) => sum + c, 0n);
  const sharedPeriod =
    rows.length &&
    rows.every((row) => rankingPeriod(row) === rankingPeriod(rows[0]))
      ? rankingPeriod(rows[0])
      : "";
  return (
    <section className="buyin-rankings" aria-label="百应逐视频排名">
      <div className="actions" role="group" aria-label="切换视频榜单">
        {(["settlement", "gmv"] as const).map((key) => (
          <button
            type="button"
            key={key}
            className={metric === key ? "primary" : undefined}
            aria-pressed={metric === key}
            onClick={() => setSelection(key)}
          >
            {rankingNames[key]} · {rankingRows(task, key).length}/10
          </button>
        ))}
      </div>
      {linkProgress && <p><b>{linkProgress}</b></p>}
      {actions?.(metric)}
      {sharedPeriod && <p className="hint">统计期 · {sharedPeriod}</p>}
      {rows.length ? (
        <>
          <p>
            本榜已核实成交 GMV 小计{" "}
            <b>{known.length ? yuanText(total) : "待补"}</b> · 已有精确金额{" "}
            {known.length}/{rows.length} 条
          </p>
          <div className="buyin-ranking-table">
            <table>
              <thead>
                <tr>
                  <th>排名</th>
                  <th>视频与原文</th>
                  <th>结算金额（原始档位）</th>
                  <th>销量（原始值）</th>
                  <th>精确成交 GMV</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((v, index) => {
                  const exact = exactGmvCents(v);
                  const workUrl = publicWorkUrl(v);
                  return (
                    <tr key={v.id}>
                      <td>
                        {(metric === "settlement"
                          ? v.settlementRank
                          : v.gmvRank) ?? index + 1}
                      </td>
                      <td>
                        <details>
                          <summary>
                            {v.title}
                            <small>
                              {[v.author, v.publishedAt, !workUrl && "作品链接待补"].filter(Boolean).join(" · ")}
                            </small>
                          </summary>
                          <div className="video-body">
                            <div className="actions">
                              <Source url={workUrl}>打开视频</Source>
                              <Source url={v.productUrl}>商品链接</Source>
                              <Source url={v.sourceUrl}>官方榜单来源</Source>
                              {v.gmvSourceUrl &&
                                v.gmvSourceUrl !== v.sourceUrl && (
                                  <Source url={v.gmvSourceUrl}>
                                    逐视频成交来源
                                  </Source>
                                )}
                            </div>
                            {!sharedPeriod && rankingPeriod(v) && (
                              <small>统计期 · {rankingPeriod(v)}</small>
                            )}
                            {(v.gmvMetric || v.sourceUnit) && (
                              <small>
                                {[v.gmvMetric, v.sourceUnit]
                                  .filter(Boolean)
                                  .join(" · ")}
                              </small>
                            )}
                            <ProductCards
                              cards={v.productCards}
                              checked={v.cardChecked}
                              platform={v.platform}
                              videoUrl={workUrl}
                            />
                            <SpeechSlices taskId={task.id} video={v} />
                          </div>
                        </details>
                      </td>
                      <td>
                        {v.settlementAmountText ||
                          (v.settlementAmount != null
                            ? v.settlementAmount + " 元"
                            : "待补")}
                        {v.settlementUnit && (
                          <small>原始单位 · {v.settlementUnit}</small>
                        )}
                      </td>
                      <td>
                        {v.salesVolumeText ||
                          (v.salesVolume != null
                            ? v.salesVolume + " 件"
                            : "待补")}
                      </td>
                      <td>{exact === null ? "来源未提供" : yuanText(exact)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <p className="hint">{`本期尚未取得${rankingNames[metric]}的逐视频记录。`}</p>
      )}
    </section>
  );
}
