import { useEffect, useRef, useState } from "react";
import { fetchEventSource } from "@microsoft/fetch-event-source";
import { Check, History, RotateCcw, X } from "lucide-react";
import { api, approveScript, triggerUnauthorized } from "../core/api";
import { Link } from "../core/router";
import type { ScriptStatus, Segment } from "../core/types";
import { scriptLabels } from "./libraryData";
import type { RegenerationSource } from "./researchApi";
import {
  errorText,
  Field,
  fmtDate,
  Loading,
  Problem,
  useAction,
  useLoad,
} from "./shared";

type Verdict = "approve" | "reject";
type ReviewState = {
  scriptId: string;
  version: number;
  status: ScriptStatus;
  eligible: boolean;
  canRewrite: boolean;
  taskId?: string;
  generationMode?: string;
  regeneratedFrom?: RegenerationSource;
  history: {
    id: string;
    version: number;
    decision: Verdict;
    reason: string;
    actor: string;
    createdAt: string;
  }[];
  rewrite: {
    id: string;
    status: "running" | "done" | "error";
    baseVersion: number;
    newVersion?: number;
    message?: string;
  } | null;
};
type Update = {
  message?: string;
  stage?: string;
  index?: number;
  segment?: { label?: string; speech?: string; visual?: string };
  version?: number;
  memoryReferences?: number;
};
type Log = {
  message: string;
  memoryReferences?: number;
  segments: Record<number, NonNullable<Update["segment"]>>;
};
const emptyLog = (): Log => ({ message: "", segments: {} });

export function HumanReview({
  scriptId,
  displayedVersion,
  segments,
  lockedSegmentIds = [],
  legacyCanApprove,
  onChanged,
}: {
  scriptId: string;
  displayedVersion: number;
  segments: Segment[];
  lockedSegmentIds?: string[];
  legacyCanApprove: boolean;
  onChanged?: () => void;
}) {
  const base = "/api/scripts/" + encodeURIComponent(scriptId);
  const state = useLoad(scriptId, () =>
    api.get<ReviewState>(base + "/human-review"),
  );
  const action = useAction();
  const [notes, setNotes] = useState(""),
    [writing, setWriting] = useState(false),
    [log, setLog] = useState<Log>(emptyLog);
  const [notice, setNotice] = useState(""),
    [streamError, setStreamError] = useState("");
  const [selection, setSelection] = useState<{version: number; ids: string[]}>({version: displayedVersion, ids: []});
  const selected = selection.version === displayedVersion
    ? selection.ids.filter((id) => segments.some((s) => s.id === id) && !lockedSegmentIds.includes(id))
    : [];
  const controller = useRef<AbortController | null>(null),
    changed = useRef(onChanged),
    live = useRef(true);
  changed.current = onChanged;
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
      controller.current?.abort();
    };
  }, []);
  function update(d: Update) {
    if (!live.current) return;
    setLog((old) => ({
      message: d.message || old.message,
      memoryReferences: d.memoryReferences ?? old.memoryReferences,
      segments:
        d.segment && d.index != null
          ? { ...old.segments, [d.index]: d.segment }
          : old.segments,
    }));
  }
  const running =
    state.data?.rewrite?.status === "running" ? state.data.rewrite.id : null;
  useEffect(() => {
    if (!running || writing) return;
    const es = new EventSource(
      base + "/human-rewrite/" + encodeURIComponent(running) + "/events",
    );
    let closed = false;
    function receive(event: Event) {
      if (closed) return;
      if (!(event instanceof MessageEvent)) {
        if (event.type === "error") {
          if (es.readyState === EventSource.CLOSED) {
            closed = true;
            es.close();
            setStreamError("进度连接已关闭，正在核对最新审核状态。");
            state.reload();
          } else {
            setStreamError("进度连接中断，正在恢复。");
          }
        }
        return;
      }
      let d: Update;
      try {
        d = JSON.parse(event.data) as Update;
      } catch {
        return;
      }
      update(d);
      if (event.type === "complete" || event.type === "error") {
        closed = true;
        es.close();
        if (event.type === "error") {
          setStreamError(d.message || "本次 AI 重写失败。");
        } else {
          setNotice("重写已完成，请审核新版本。");
          setStreamError("");
          changed.current?.();
        }
        state.reload();
      }
    }
    es.onopen = () => {
      if (!closed) setStreamError("");
    };
    for (const e of ["start", "progress", "complete", "error"])
      es.addEventListener(e, receive);
    return () => {
      closed = true;
      es.close();
    };
  }, [running, writing, base, state.reload]);
  if (state.error) return <Problem text={state.error} retry={state.reload} />;
  if (!state.data) return <Loading />;
  const review = state.data;
  if (review.version !== displayedVersion)
    return (
      <Problem
        text="脚本已有新版本，请刷新正文后继续审核。"
        retry={onChanged}
      />
    );
  if (!review.eligible) {
    if (!legacyCanApprove || review.status !== "revision_ready")
      return (
        <section className="glass sheet">
          <div className="section-head">
            <h2>人工审核</h2>
          </div>
          <p className="hint">此稿使用旧版审核流程，当前没有可用的业务审核操作。</p>
        </section>
      );
    return (
      <section className="glass sheet">
        <button
          disabled={action.pending}
          onClick={() =>
            action.run(async () => {
              await approveScript(scriptId, displayedVersion);
              onChanged?.();
            })
          }
        >
          确认历史脚本
        </button>
        <Problem text={action.error} retry={onChanged} />
      </section>
    );
  }
  const judged = review.history.find((item) => item.version === review.version);
  const canDecide = !judged && review.status !== "approved";
  const busy = writing || !!running || action.pending;
  async function decide(decision: Verdict) {
    await action.run(async () => {
      const next = await api.post<ReviewState>(base + "/human-review", {
        expectedVersion: review.version,
        decision,
        ...(notes.trim() ? { reason: notes.trim() } : {}),
      });
      state.setData(next);
      setNotes("");
      setNotice(
        decision === "approve" ? "已通过本版脚本。" : "已保存不通过原因。",
      );
      setStreamError("");
      changed.current?.();
    });
  }
  async function rewrite() {
    if (controller.current || busy || !selected.length) return;
    const abort = new AbortController();
    controller.current = abort;
    setLog(emptyLog());
    setStreamError("");
    setNotice("");
    setWriting(true);
    let terminal = false;
    try {
      await fetchEventSource(base + "/human-rewrite", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        credentials: "same-origin",
        openWhenHidden: true,
        signal: abort.signal,
        body: JSON.stringify({
          expectedVersion: review.version,
          segmentIds: selected,
          ...(notes.trim() ? { instructions: notes.trim() } : {}),
        }),
        async onopen(response) {
          if (response.status === 401) {
            triggerUnauthorized();
            throw Error("登录已过期，请重新登录。");
          }
          if (
            !response.ok ||
            !response.headers.get("content-type")?.includes("text/event-stream")
          ) {
            const body = await response.json().catch(() => ({}));
            throw Error(body.error || "未能启动重写，请重新读取审核状态。");
          }
        },
        onmessage(event) {
          if (!event.data) return;
          let d: Update;
          try {
            d = JSON.parse(event.data) as Update;
          } catch {
            return;
          }
          update(d);
          if (event.event === "error") {
            terminal = true;
            throw Error(d.message || "本次 AI 重写失败。");
          }
          if (event.event === "complete") {
            terminal = true;
            abort.abort();
            if (live.current) {
              setNotice("重写已完成，请审核新版本。");
              setNotes("");
              changed.current?.();
            }
          }
        },
        onclose() {
          if (!terminal) throw Error("进度连接中断，正在核对服务端执行状态。");
        },
        onerror(error) {
          throw error;
        },
      });
    } catch (e) {
      if (live.current) setStreamError(errorText(e));
    } finally {
      controller.current = null;
      if (live.current) {
        setWriting(false);
        state.reload();
      }
    }
  }
  const previousReason = judged?.decision === "reject" && !!judged.reason;
  return (
    <section className="glass sheet human-review">
      <div className="section-head">
        <h2>人工审核</h2>
        <span className="pill">
          版本 {review.version} · {scriptLabels[review.status] || review.status}
        </span>
      </div>
      {review.regeneratedFrom && (
        <p className="review-result">
          <Link to={"/knowledge/scripts/" + encodeURIComponent(review.regeneratedFrom.scriptId)}>查看打回原稿</Link>
          <span> · 版本 {review.regeneratedFrom.version}</span>
          <span className="verbatim">{review.regeneratedFrom.reason}</span>
        </p>
      )}
      {judged && (
        <p className="review-result">
          <strong>
            {judged.decision === "approve" ? "本版已通过" : "本版未通过"}
          </strong>{" "}
          · {judged.actor}
          {judged.reason && <span className="verbatim">{judged.reason}</span>}
        </p>
      )}
      {(canDecide || review.canRewrite) && (
        <Field label="审核意见或 AI 重写要求">
          <textarea
            rows={3}
            value={notes}
            disabled={busy}
            maxLength={4000}
            onChange={(e) => setNotes(e.target.value)}
            placeholder={
              previousReason
                ? "可补充要求，留空沿用本版不通过原因。"
                : "可选：填写不通过原因，或对所选段落的修改要求。"
            }
          />
        </Field>
      )}
      {review.canRewrite && (
        <div role="group" aria-label="选择 AI 可修改的段落">
          <h3>选择 AI 可修改的段落</h3>
          {segments.map((segment, index) => {
            const locked = lockedSegmentIds.includes(segment.id);
            return (
              <div className="review-row" key={segment.id}>
                <label>
                  <input type="checkbox" checked={selected.includes(segment.id)} disabled={busy || locked}
                    onChange={(event) => setSelection({version: displayedVersion,
                      ids: event.target.checked ? [...selected, segment.id] : selected.filter((id) => id !== segment.id)})} />
                  <span><b>{index + 1}. {segment.label || "段落"}{locked ? " · 已锁定" : ""}</b>
                    <small>{(segment.speech || segment.visual || "").slice(0, 64)}</small></span>
                </label>
              </div>
            );
          })}
        </div>
      )}
      <div className="actions">
        {canDecide && (
          <>
            <button
              className="primary"
              disabled={busy}
              onClick={() => decide("approve")}
            >
              <Check size={15} />
              通过
            </button>
            <button disabled={busy} onClick={() => decide("reject")}>
              <X size={15} />
              不通过
            </button>
          </>
        )}
        {review.canRewrite && (
          <button
            disabled={busy || !selected.length}
            onClick={rewrite}
          >
            <RotateCcw size={15} />
            {writing || running ? "正在重写…" : "重写所选段落" + (selected.length ? "（" + selected.length + "）" : "")}
          </button>
        )}
      </div>
      <Problem text={action.error || streamError} retry={state.reload} />
      {notice && (
        <p className="success" role="status">
          {notice}
        </p>
      )}
      {(writing ||
        running ||
        log.message ||
        review.rewrite?.status === "error") && (
        <div className="rewrite-log" aria-live="polite">
          <strong>AI 重写进度</strong>
          <p>{log.message || review.rewrite?.message || "正在等待模型输出…"}</p>
          {!!log.memoryReferences && <p className="hint">重写参考 · 团队记忆 {log.memoryReferences} 条</p>}
          {Object.entries(log.segments).map(([i, s]) => (
            <div key={i}>
              <b>{s.label || "段落"}</b>
              <p className="verbatim">{s.speech}</p>
              {s.visual && <small>{s.visual}</small>}
            </div>
          ))}
        </div>
      )}
      {review.history.length > 0 && (
        <details className="disclosure">
          <summary>
            <History size={14} />
            审核记录（{review.history.length}）
          </summary>
          {review.history.map((h) => (
            <p key={h.id} className="review-history">
              <b>
                版本 {h.version} ·{" "}
                {h.decision === "approve" ? "通过" : "不通过"}
              </b>
              <small>
                {h.actor} · {fmtDate(h.createdAt)}
              </small>
              <span className="verbatim">{h.reason}</span>
            </p>
          ))}
        </details>
      )}
    </section>
  );
}
