import { useState } from "react";
import { Check } from "lucide-react";
import { research, type Research } from "./researchApi";
import { Empty, Field, Source } from "./shared";
import type { Save } from "./SourceVideos";
import { ProductCards } from "./ProductCards";
import { matchLabel } from "./videoMatch";
import { BenchmarkTranscript } from "./BenchmarkTranscript";
import { BenchmarkProductLink } from "./BenchmarkProductLink";
import { BenchmarkCartCheck } from "./CartCheck";
import { BenchmarkVerification } from "./BenchmarkVerification";
import { SpeechSlices } from "./SpeechSlices";

const cardAssessment = {
  missing: "缺可核对的抖音商品链接，请从该作品的挂车补录商品详情。",
  same: "挂车商品与研究商品为同一 SKU。",
  related: "挂车商品属于同一大类，为不同 SKU。",
  different: "挂车商品未匹配本任务大类，请核对所附商品。",
  check: "已有商品链接，品类需人工核验。",
  self: "本品百应原片，无需另查挂车商品。",
};

export function BenchmarkRoundActions({ task, busy, canRestart, restart }: {
  task: Research;
  busy: boolean;
  canRestart: boolean;
  restart: (reason: string, searchQueries: string[]) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [reason, setReason] = useState("");
  const [queryText, setQueryText] = useState("");
  const report = task.sourceReports?.benchmarks;
  const history = task.rejectedBenchmarkRounds ?? [];
  const queries = queryText.split(/\r?\n/).map(query => query.trim()).filter(Boolean);
  const validQueries = queries.length > 0 && queries.length <= 10 && queries.every(query => query.length <= 120);
  const canReject = canRestart && Boolean(task.benchmarks.length || report?.searchCount || report?.searches?.length || report?.collectedAt);

  return (
    <>
      {canReject && !editing && (
        <button type="button" disabled={busy} onClick={() => {
          setReason("");
          setQueryText((task.searchQueries ?? [task.query]).join("\n"));
          setEditing(true);
        }}>打回整轮并重搜</button>
      )}
      {canReject && editing && (
        <form className="form-grid" aria-label="整轮打回" onSubmit={(event) => {
          event.preventDefault();
          if (!busy && reason.trim() && validQueries) void restart(reason.trim(), queries);
        }}>
          <p className="hint wide">整轮打回会清除本轮候选和已选对标，可在打回记录查看。</p>
          <Field label="整轮打回原因" wide>
            <textarea required maxLength={600} rows={2} value={reason}
              onChange={(event) => setReason(event.target.value)} />
          </Field>
          <Field label="重搜关键词" wide>
            <textarea required maxLength={1209} rows={4} value={queryText}
              onChange={(event) => setQueryText(event.target.value)} />
          </Field>
          <p className="hint wide">每行一个搜索词，最多 10 个，每个不超过 120 字。</p>
          <div className="actions wide">
            <button type="button" disabled={busy} onClick={() => setEditing(false)}>取消</button>
            <button type="submit" className="primary" disabled={busy || !reason.trim() || !validQueries}>打回并重新搜索</button>
          </div>
        </form>
      )}
      {!!history.length && (
        <details>
          <summary>整轮打回记录（{history.length}）</summary>
          {history.slice().reverse().map(round => (
            <article key={round.revision}>
              <p>{round.by} · {round.at} · {round.reason}</p>
              <p>原搜索词 · {round.searchQueries.join("、")}</p>
              <p>重搜关键词 · {round.nextSearchQueries.join("、")}</p>
              {round.benchmarkPublicationWindow && (
                <p>原作品发布时间范围 · {round.benchmarkPublicationWindow.start} 至 {round.benchmarkPublicationWindow.end}</p>
              )}
              {!!round.candidates.length && (
                <ul>
                  {round.candidates.map(row => (
                    <li key={row.id}>
                      <Source url={row.url}>{row.title}</Source>
                      {row.publishedAt && ` · ${row.publishedAt}`}
                      {round.acceptedIds.includes(row.id) && " · 曾采用"}
                    </li>
                  ))}
                </ul>
              )}
            </article>
          ))}
        </details>
      )}
    </>
  );
}

export function Review({
  task,
  save,
  saveSelection,
  busy,
  write,
  editSource,
  error,
  checkCarts,
  findLinked,
}: {
  task: Research;
  save: Save;
  saveSelection: Save;
  busy: boolean;
  write: boolean;
  editSource: boolean;
  error: string;
  checkCarts: () => void;
  findLinked: () => void;
}) {
  const [choices, setChoices] = useState<Record<string, boolean>>({});
  const visibleIds = new Set(task.benchmarks.map((v) => v.id));
  const accepted = new Set(task.acceptedIds);
  const ids = [
    ...task.acceptedIds.filter(id => visibleIds.has(id) && choices[id] !== false),
    ...Object.keys(choices).filter(id => visibleIds.has(id) && choices[id] && !accepted.has(id)),
  ];
  const selectionChanged = ids.length !== task.acceptedIds.length || ids.some(id => !task.acceptedIds.includes(id));
  const [deleting, setDeleting] = useState("");
  const [reason, setReason] = useState("");
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [verifying, setVerifying] = useState(false);
  function choose(id: string, selected: boolean) {
    setChoices(previous => ({ ...previous, [id]: selected }));
  }
  const pending = task.benchmarks.filter(
    (v) =>
      ids.includes(v.id) &&
      !task.acceptedIds.includes(v.id) &&
      !v.benchmarkCheck &&
      ((v.eligibilityMissing?.length ?? 1) > 0 ||
        v.cartSelectionStatus === "missing" ||
        v.cartSelectionStatus === "different"),
  );
  const outstanding = pending.filter((v) => !notes[v.id]?.trim());
  const partialReview = !task.batchPresented && task.benchmarks.length > 0;
  const canReview = task.batchPresented || partialReview;
  const reviewHint = !canReview
    ? `本期已收集 ${task.benchmarks.length} / ${task.candidateCount} 条，补齐后可确认。`
    : !ids.length
      ? "先勾选要采用的作品。"
      : outstanding.length
        ? `已选作品中有 ${outstanding.length} 条需填写核验依据。`
        : partialReview
          ? `已取得 ${task.benchmarks.length} / ${task.candidateCount} 条，可先采用已选作品，进入脚本生成。`
          : "确认后进入脚本生成。";
  function submitSelection() {
    if (busy || !ids.length || !canReview) return;
    if (outstanding.length) {
      setVerifying(true);
      return;
    }
    return saveSelection(async () => {
      const next = await research.act(task, "review", {
        acceptedIds: ids,
        ...(partialReview ? { useAvailable: true } : {}),
        verificationNotes: Object.fromEntries(
          pending.map((v) => [v.id, notes[v.id].trim()]),
        ),
      });
      setChoices({});
      setVerifying(false);
      return next;
    });
  }
  return (
    <>
      <BenchmarkCartCheck task={task} busy={busy} write={editSource} check={checkCarts}
        findLinked={findLinked} selectionChanged={selectionChanged} />
      <div className="section-head">
        <h3>人工筛选</h3>
        <span className="hint">
          候选 {task.benchmarks.length} / {task.candidateCount} · 已选{" "}
          {ids.length}
        </span>
      </div>
      {task.benchmarks.map((v) => (
        <div className="benchmark-review-item" key={v.id}>
          <div className="review-row">
            <label>
              <input
                type="checkbox"
                checked={ids.includes(v.id)}
                disabled={!write || busy}
                onChange={(event) => choose(v.id, event.target.checked)}
              />
              <span>
                <b>{v.title}</b>
                <small>
                  {[v.platform, matchLabel(v.matchType)]
                    .filter(Boolean)
                    .join(" · ")}
                </small>
                <small>
                  {v.searchQuery || v.query || task.query} ·{" "}
                  {v.publishedAt || "发布日期待核验"} ·{" "}
                  {v.likes == null ? "点赞待核验" : v.likes + " 赞"} ·{" "}
                  {v.followerCount == null
                    ? "粉丝待核验"
                    : v.followerCount + " 粉丝"}
                </small>
                <small>
                  {v.benchmarkCheck
                    ? "人工核验 · " +
                      v.benchmarkCheck.by +
                      " · " +
                      v.benchmarkCheck.note
                    : (v.eligibilityMissing?.length ?? 1) > 0
                      ? "待核验 · " +
                        (v.eligibilityMissing?.join("、") ||
                          "历史候选缺少筛选记录")
                      : "筛选条件已齐，待人工判断"}
                  {task.acceptedIds.includes(v.id) && " · 已采用"}
                </small>
                {v.cartSelectionStatus && <small>{cardAssessment[v.cartSelectionStatus]}</small>}
                {!!v.matchedSellingPoints?.length && <small>命中卖点 · {v.matchedSellingPoints.join("、")}</small>}
              </span>
            </label>
            <Source url={v.url}>打开作品</Source>
            {v.matchedSellingPoints?.length ? <Source url={v.productUrl}>实际关联商品</Source> : null}
            {v.searchUrl && <Source url={v.searchUrl}>搜索页</Source>}
            {v.productEvidenceUrl && v.productEvidenceUrl !== v.url && (
              <Source url={v.productEvidenceUrl}>商品关联依据</Source>
            )}
            {v.interactionEvidenceUrl && (
              <Source url={v.interactionEvidenceUrl}>互动证据</Source>
            )}
            {editSource && (
              <BenchmarkTranscript
                task={task}
                video={v}
                save={save}
                busy={busy}
              />
            )}
            {write && (
              <button
                type="button"
                aria-label={"打回 " + v.title}
                disabled={busy}
                onClick={() => {
                  setDeleting(v.id);
                  setReason("");
                }}
              >
                打回
              </button>
            )}
            {deleting === v.id && (
              <form
                className="inline-confirm"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (busy || !reason.trim()) return;
                  void save(async () => {
                    const next = await research.remove(task, v.id, reason);
                    setDeleting("");
                    return next;
                  });
                }}
              >
                <input
                  autoFocus
                  aria-label="单条打回原因"
                  placeholder="填写打回原因（回车确认，Esc 取消）"
                  required
                  value={reason}
                  maxLength={600}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") setDeleting("");
                  }}
                  onChange={(e) => setReason(e.target.value)}
                />
                <button type="button" onClick={() => setDeleting("")}>取消</button>
                <button
                  type="submit"
                  className="primary"
                  disabled={busy || !reason.trim()}
                >
                  确认打回
                </button>
              </form>
            )}
          </div>
          {(v.matchReason || v.similarityEvidence) && (
            <p className="hint">
              匹配依据 · {v.matchReason || v.similarityEvidence}
            </p>
          )}
          <ProductCards
            explicitLinks
            cards={v.productCards}
            checked={v.cardChecked}
            anchorLookupComplete={v.anchorLookupComplete || !!v.cartCheckedAt}
            platform={v.platform}
            videoUrl={v.url}
          />
          <SpeechSlices taskId={task.id} video={v} />
          {editSource && <BenchmarkProductLink task={task} video={v} save={save} busy={busy} />}
        </div>
      ))}
      {task.benchmarks.length === 0 && (
        <Empty title="还没有对标候选">搜索或导入本次检索的视频。</Empty>
      )}
      {!!task.rejectedBenchmarks?.length && (
        <details>
          <summary>单条打回记录（{task.rejectedBenchmarks.length}）</summary>
          {task.rejectedBenchmarks.map((r, index) => (
            <article key={index}>
              <p>
                <Source url={r.url}>{r.title}</Source> · {r.by} · {r.at} ·{" "}
                {r.reason || "未填写原因"}
              </p>
              {r.snapshot && (
                <details>
                  <summary>移出时的核验记录</summary>
                  <p>
                    {[
                      r.snapshot.platform,
                      r.snapshot.publishedAt,
                      r.snapshot.likes != null && r.snapshot.likes + " 赞",
                      r.snapshot.followerCount != null &&
                        r.snapshot.followerCount + " 粉丝",
                      r.snapshot.searchQuery || r.snapshot.query,
                      r.snapshot.similarityEvidence,
                      r.snapshot.benchmarkCheck?.note,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                  <Source url={r.snapshot.productEvidenceUrl}>商品证据</Source>{" "}
                  <Source url={r.snapshot.interactionEvidenceUrl}>
                    互动证据
                  </Source>{" "}
                  <Source url={r.snapshot.searchUrl}>搜索页</Source>
                </details>
              )}
              {r.replacedBy && (
                <p>
                  本期补位 ·{" "}
                  <Source url={r.replacedBy.url}>{r.replacedBy.title}</Source> ·{" "}
                  {r.replacedBy.at}{" "}
                  <Source url={r.replacedBy.sourceUrl}>补位来源</Source>
                </p>
              )}
            </article>
          ))}
        </details>
      )}
      {write && (
        <div className="actions benchmark-review-actions">
          <button type="button" className="primary"
            disabled={busy || !ids.length || !canReview}
            aria-describedby="benchmark-review-hint" onClick={submitSelection}>
            <Check size={16} />
            {partialReview ? "先采用" : "确认保留"} {ids.length} 条
          </button>
          <p id="benchmark-review-hint" className="hint">
            {busy ? "正在处理本期任务。" : reviewHint}
          </p>
        </div>
      )}
      {write && verifying && (
        <BenchmarkVerification rows={pending} selectedCount={ids.length}
          notes={notes} busy={busy} error={error}
          updateNotes={(changes) => setNotes((previous) => ({ ...previous, ...changes }))}
          uncheck={(id) => choose(id, false)}
          close={() => setVerifying(false)} confirm={submitSelection} />
      )}
    </>
  );
}
