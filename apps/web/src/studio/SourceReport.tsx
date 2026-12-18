import { ListChecks } from "lucide-react";
import { useState } from "react";
import { formats, research, type RankedVideo, type ResearchSourceReport, type SourceStage } from "./researchApi";
import { fmtDate, Source, Field, Loading, Problem, usePageRead } from "./shared";
import { ProductCards } from "./ProductCards";
import { matchLabel } from "./videoMatch";
import { canClassifyLead } from "./leadFormat";
import { RankedCitation } from "./BuyinRankTables";

export function SourceReport({
  report,
  saved,
  confirmed,
  saveFormat,
  busy,
  error,
  candidates = [],
}: {
  report: ResearchSourceReport;
  saved?: { taskId: string; stage: SourceStage; revision: number };
  confirmed?: number;
  saveFormat?: (url: string, format: string) => Promise<void>;
  busy?: boolean;
  error?: string;
  candidates?: RankedVideo[];
}) {
  const [editing, setEditing] = useState("");
  const [searchesOpen, setSearchesOpen] = useState(false);
  const [leadsOpen, setLeadsOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [searchLimit, setSearchLimit] = useState(40);
  const needsDetails = expanded && saved && (
    (report.leadCount && !report.leads) || (report.searchCount && !report.searches)
  );
  const fetched = usePageRead(needsDetails ? `${saved.taskId}:${saved.stage}:${saved.revision}` : "inline-report",
    (signal) => needsDetails ? research.sourceReport(saved.taskId, saved.stage, signal) : Promise.resolve(undefined));
  const leads = report.leads ?? fetched.data?.leads ?? [];
  const searches = report.searches ?? fetched.data?.searches ?? [];
  const leadCount = report.leadCount ?? leads.length;
  const searchCount = report.searchCount ?? searches.length;
  const pendingDetails = needsDetails && !fetched.data && (
    fetched.error ? <Problem text={fetched.error} retry={fetched.reload} /> : <Loading />
  );
  const empty = confirmed === 0;
  return (
    <section
      className={"source-report" + (empty ? " needs-evidence" : "")}
      aria-label="采集来源与核验状态"
    >
      <div className="actions">
        <ListChecks size={18} aria-hidden="true" />
        <strong>{empty ? "未取得可核验样本" : "来源记录"}</strong>
        {leadCount > 0 && (
          <span className="pill">待核验 {leadCount} 条</span>
        )}
        <Source url={report.sourceUrl}>打开来源</Source>
        {report.collectedAt && <small>{fmtDate(report.collectedAt)}</small>}
      </div>
      {empty && (
        <p className="hint">
          {leadCount
            ? "候选链接仍需补充证据后才能计入样本。"
            : "可补充带有商品归属、发布时间、点赞数和形式的来源数据，再次核验。"}
        </p>
      )}
      {report.warnings?.map((warning, index) => (
        <p className="hint source-warning" key={index}>
          {warning}
        </p>
      ))}
      {searchCount > 0 && (
        <details className="disclosure" onToggle={(event) => {
          if (event.currentTarget !== event.target) return;
          setSearchesOpen(event.currentTarget.open);
          if (event.currentTarget.open) setExpanded(true);
        }}>
          <summary>已执行的平台搜索（{searchCount} 次）</summary>
          {searchesOpen && (searches.length ? <>
          <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>核查日</th>
                <th>来源平台</th>
                <th>搜索词</th>
                <th>本词候选</th>
              </tr>
            </thead>
            <tbody>
              {searches.slice(-searchLimit).reverse().map((entry, index) => (
                <tr key={index}>
                  <td>{entry.observedOn}</td>
                  <td>
                    {[entry.platform, entry.provider]
                      .filter(Boolean)
                      .join(" · ") || "—"}
                  </td>
                  <td>
                    {entry.searchUrl ? (
                      <Source url={entry.searchUrl}>{entry.query}</Source>
                    ) : (
                      entry.query
                    )}
                  </td>
                  <td>
                    {entry.candidates ?? "未取得数量"}
                    {entry.status &&
                      " · " +
                        {
                          completed: "已完成",
                          partial: "部分返回",
                          failed: "检索失败",
                        }[entry.status]}
                    {!!entry.candidateIds?.length && (
                      <details>
                        <summary>关联候选</summary>
                        {entry.candidateIds.map((id) => {
                          const video = candidates.find((v) => v.id === id);
                          return (
                            <div key={id}>
                              {video ? (
                                <RankedCitation row={video} />
                              ) : (
                                id
                              )}
                            </div>
                          );
                        })}
                      </details>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
          {searchLimit < searches.length && (
            <button type="button" onClick={() => setSearchLimit((n) => n + 40)}>查看更多搜索回执</button>
          )}
          </> : pendingDetails)}
        </details>
      )}
      {leadCount > 0 && (
        <details className="disclosure" onToggle={(event) => {
          setLeadsOpen(event.currentTarget.open);
          if (event.currentTarget.open) setExpanded(true);
        }}>
          <summary>查看待核验视频链接（{leadCount}）</summary>
          {leadsOpen && (leads.length ? leads.map((lead) => (
            <div className="lead-item" key={lead.url}>
              <Source url={lead.url}>
                {[
                  lead.platform,
                  matchLabel(lead.matchType),
                  lead.title || lead.url,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </Source>
              {(lead.matchReason || lead.similarityEvidence) && (
                <small>{lead.matchReason || lead.similarityEvidence}</small>
              )}
              <ProductCards
                cards={lead.productCards}
                checked={lead.cardChecked}
                platform={lead.platform}
                videoUrl={lead.url}
              />
              {saveFormat &&
                canClassifyLead(lead) &&
                (editing === lead.url ? (
                  <form
                    className="lead-format-form"
                    onSubmit={(event) => {
                      event.preventDefault();
                      const selected = new FormData(event.currentTarget).get(
                        "format",
                      );
                      if (
                        !busy &&
                        typeof selected === "string" &&
                        formats.includes(selected)
                      )
                        void saveFormat(lead.url, selected);
                    }}
                  >
                    <p className="hint">
                      来源记录 · {lead.publishedAt?.slice(0, 10)} ·{" "}
                      {lead.likes?.toLocaleString("zh-CN")} 赞　
                      <Source url={lead.url}>打开原视频核对</Source>
                    </p>
                    <Field label="视频形式">
                      <select
                        required
                        name="format"
                        defaultValue=""
                        disabled={busy}
                      >
                        <option value="" disabled>
                          选择核对后的形式
                        </option>
                        {formats.map((f) => (
                          <option key={f} value={f}>
                            {f}
                          </option>
                        ))}
                      </select>
                    </Field>
                    <div className="actions">
                      <button className="primary" disabled={busy}>
                        {busy ? "保存中…" : "确认视频形式"}
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => setEditing("")}
                      >
                        取消
                      </button>
                    </div>
                    <Problem text={error} />
                  </form>
                ) : (
                  <button disabled={busy} onClick={() => setEditing(lead.url)}>
                    核对视频形式
                  </button>
                ))}
            </div>
          )) : pendingDetails)}
        </details>
      )}
    </section>
  );
}
