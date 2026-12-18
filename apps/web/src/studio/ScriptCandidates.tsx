import { useState } from "react";
import { FileText } from "lucide-react";
import { Link } from "../core/router";
import type { Session } from "../core/types";
import { can, isSafeFrameUrl } from "./shared";
import { generationState, DEFAULT_CANDIDATE_COUNT, MAX_CANDIDATE_COUNT, MIN_CANDIDATE_COUNT } from "./generationState";
import { research, type Research } from "./researchApi";
import "./standardScripts.css";
import { CreatorSelect } from "./CreatorSelect";
import type { Save } from "./SourceVideos";

export function ScriptCandidates({
  task,
  session,
  busy,
  save,
  stageReady,
  analysisHref,
  benchmarksHref,
  generateCandidates,
  rewriteCandidate,
  adoptCandidate,
}: {
  task: Research;
  session: Session;
  busy: boolean;
  save: Save;
  stageReady: boolean;
  analysisHref: string;
  benchmarksHref: string;
  generateCandidates: (count: number, benchmarkIds: string[]) => void;
  rewriteCandidate: (candidateId: string, reason: string) => void;
  adoptCandidate: (candidateId: string) => void;
}) {
  const state = generationState(task);
  const [count, setCount] = useState(state.candidateCount || DEFAULT_CANDIDATE_COUNT);
  const [rewriting, setRewriting] = useState<string>();
  const [reason, setReason] = useState("");
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const canGenerate = stageReady && can(session, "script.create");
  const selected = new Set(state.selectedIds);
  const candidates = state.batch?.candidates ?? [];
  const stale = Boolean(state.batch?.stale);
  const ready = candidates.filter((candidate) => candidate.status === "ready");
  const aiMode = task.creatorMode === "ai";
  const creatorReady = !aiMode || Boolean(task.aiCreator?.name && task.aiCreator?.style);
  const hint = state.nextAction?.kind === "benchmarks"
    ? "请先回到第 4 步完成人工采用。"
    : state.nextAction?.kind === "analysis"
      ? "请先补齐三条有原文证据的商品卖点。"
      : state.adopted
        ? "已采用候选脚本，可继续编辑。"
        : !creatorReady
          ? "请先在达人来源里生成 AI 达人风格。"
          : "选择本次使用的对标和份数，生成完整脚本候选。";
  function toggle(id: string, checked: boolean) {
    const ids = checked ? [...state.selectedIds, id] : state.selectedIds.filter((value) => value !== id);
    void save(() => research.selectForGeneration(task, ids));
  }
  function submitRewrite(candidateId: string) {
    if (busy) return;
    rewriteCandidate(candidateId, reason.trim());
    setRewriting(undefined);
    setReason("");
  }
  return (
    <>
      {state.adopted && task.scriptId && (
        <p className="hint">
          已采用候选脚本。<Link to={"/knowledge/scripts/" + encodeURIComponent(task.scriptId)}>打开脚本编辑</Link>
        </p>
      )}
      {!state.adopted && (
        <>
          <fieldset className="style-choice" disabled={busy || !stageReady}>
            <legend>本次使用的对标</legend>
            {state.available.map((video) => (
              <div className="review-row" key={video.id}>
                <label>
                  <input type="checkbox" checked={selected.has(video.id)}
                    onChange={(event) => toggle(video.id, event.target.checked)} />
                  <span><b>{video.title}</b></span>
                </label>
              </div>
            ))}
            {!state.selectedIds.length && <p className="hint">请至少选择一条对标。</p>}
          </fieldset>
          <CreatorSelect task={task} save={save} busy={busy} candidateMode preview={!canGenerate} />
          <div className="actions">
            <label>
              候选份数
              <input type="number" min={MIN_CANDIDATE_COUNT} max={MAX_CANDIDATE_COUNT}
                value={count} disabled={busy || !stageReady}
                onChange={(event) => setCount(Math.max(MIN_CANDIDATE_COUNT, Math.min(MAX_CANDIDATE_COUNT, Number(event.target.value) || DEFAULT_CANDIDATE_COUNT)))} />
            </label>
            <button type="button" className="primary"
              disabled={busy || !canGenerate || !state.selectedIds.length || state.sourcedPoints < 3 || !creatorReady}
              onClick={() => generateCandidates(count, state.selectedIds)}>
              <FileText size={16} />{busy ? "正在生成…" : `生成 ${count} 份候选`}
            </button>
          </div>
          <p className="hint" role="status">
            {stale ? "候选生成后资料已变化；可以打回重写刷新这份候选，或重新生成全部候选。" : busy ? "正在生成完整脚本候选，八到十段…" : hint}
          </p>
          {state.nextAction?.kind === "benchmarks" && <Link className="button" to={benchmarksHref}>去第 4 步采用对标</Link>}
          {state.nextAction?.kind === "analysis" && <Link className="button" to={analysisHref}>去第 3 步补齐卖点</Link>}
        </>
      )}
      {!!candidates.length && (
        <section aria-label="脚本候选">
          <div className="section-head">
            <h3>脚本候选</h3>
            <span className="hint">
              已生成 {ready.length}/{candidates.length} 份
              {state.batch?.quality && state.batch.quality.segments > 0
                ? ` · ${state.batch.quality.segments} 段 · ${state.batch.quality.segmentsWithFrames} 段带任务视频截图`
                : ""}
            </span>
          </div>
          {candidates.map((candidate) => (
            <article className="benchmark-review-item" key={candidate.id}>
              <div className="review-row">
                <div className="grow">
                  <b>{candidate.title}</b>
                  <small>
                    {candidate.status === "ready" ? "等待比较" : candidate.error || "生成失败"}
                    {candidate.stale ? " · 生成后资料已变化，请先打回重写" : ""}
                  </small>
                </div>
                {!state.adopted && (
                  <div className="actions">
                    <button type="button" disabled={busy || !canGenerate} onClick={() => { setRewriting(candidate.id); setReason(""); }}>
                      打回重写
                    </button>
                    <button type="button" className="primary" disabled={busy || Boolean(candidate.stale) || !canGenerate || candidate.status !== "ready"}
                      onClick={() => adoptCandidate(candidate.id)}>
                      采用这份
                    </button>
                  </div>
                )}
              </div>
              {candidate.segments.length > 0 && (
                <details
                  open={Boolean(expanded[candidate.id])}
                  onToggle={(event) => {
                    const open = event.currentTarget.open;
                    setExpanded((old) => old[candidate.id] === open ? old : { ...old, [candidate.id]: open });
                  }}
                >
                  <summary>
                    {candidate.status === "ready" ? "查看全文" : "查看已生成内容"} · {candidate.segments.length} 段 ·{" "}
                    {candidate.segments.reduce((total, segment) => total + (segment.speech || "").length, 0)} 字
                  </summary>
                  {candidate.status !== "ready" && (
                    <p className="hint">生成中断前已经写出的段落，可以直接查看，也可以打回重写。</p>
                  )}
                  <ol>
                    {candidate.segments.map((segment) => (
                      <li key={segment.id}>
                        <b>{segment.label}</b>
                        <p className="verbatim">{segment.speech}</p>
                        {segment.visual && <p className="hint">画面：{segment.visual}</p>}
                        {isSafeFrameUrl(segment.sourceFrameUrl) && (
                          <>
                            <p className="hint">
                              任务视频截图
                              {segment.sourceVideoTitle ? " · " + segment.sourceVideoTitle : ""}
                              {segment.sourceFrameIndex != null ? " · 第 " + segment.sourceFrameIndex + " 句" : ""}
                            </p>
                            <div className="standard-frames">
                              <a
                                href={segment.sourceFrameUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                <img
                                  src={segment.sourceFrameUrl}
                                  loading="lazy"
                                  alt="任务视频截图"
                                />
                              </a>
                            </div>
                            {segment.sourceFrameText && (
                              <p className="hint">「{segment.sourceFrameText}」</p>
                            )}
                          </>
                        )}
                      </li>
                    ))}
                  </ol>
                </details>
              )}
              {rewriting === candidate.id && (
                <form
                  className="inline-confirm"
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (!busy) submitRewrite(candidate.id);
                  }}
                >
                  <input
                    autoFocus
                    aria-label="打回原因"
                    placeholder="可填写这份稿的问题（可留空，回车确认，Esc 取消）"
                    value={reason}
                    maxLength={600}
                    onKeyDown={(event) => {
                      if (event.key === "Escape") setRewriting(undefined);
                    }}
                    onChange={(event) => setReason(event.target.value)}
                  />
                  <button type="button" onClick={() => setRewriting(undefined)}>取消</button>
                  <button type="submit" className="primary" disabled={busy}>确认重写</button>
                </form>
              )}
            </article>
          ))}
        </section>
      )}
    </>
  );
}
