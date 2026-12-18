import { useEffect, useRef, useState } from "react";
import { Radio } from "lucide-react";
import { api } from "../core/api";
import {
  researchPath,
  stageLabels,
  type Research,
  type ResearchRun as Run,
  type Stage,
} from "./researchApi";
import { errorText, Problem } from "./shared";
import type { RankingMetric } from "./buyinRankings";
import { speechProgress } from "./speechProgress";

export type RunAction = Run["action"];
type Segment = { label?: string; speech?: string; visual?: string };
type EventData = {
  continuedRunId?: string;
  revision?: number;
  workflowStage?: Stage | "complete";
  workflowStatus?: string;
  waitReason?: string;
  stage?: string;
  message?: string;
  completed?: number;
  succeeded?: number;
  failed?: number;
  silent?: number;
  total?: number;
  steps?: { library?: string; query?: string }[];
  library?: string;
  counts?: Record<string, number>;
  count?: number;
  index?: number;
  segment?: Segment;
  title?: string;
  status?: string;
  error?: string;
  name?: string;
  sourceId?: string;
  leads?: number;
  checked?: number;
  cards?: number;
  remaining?: number;
  benchmarkId?: string;
  benchmarkTitle?: string;
  draftIndex?: number;
};
type DraftPreview = {
  title: string;
  benchmarkTitle: string;
  index: number;
  segments: Record<number, Segment>;
};
type Display = {
  workflowStage?: Stage;
  workflowStatus?: string;
  action: RunAction;
  status: Run["status"];
  resultRevision?: number;
  message: string;
  progress?: string;
  writingSources?: string;
  drafts: Record<string, DraftPreview>;
  log: string[];
  reconnecting: boolean;
};
const initial = (run: Run): Display => ({
  action: run.action,
  status: run.status,
  message: run.error || "",
  drafts: {},
  log: [],
  reconnecting: false,
});
const running = (r?: Run["status"]) => r === "queued" || r === "running";
const actions: Record<RunAction, string> = {
  continue: "任务连续执行",
  discovery: stageLabels.discovery,
  carts: "小黄车核验",
  benchmark_carts: "本期对标小黄车核验",
  benchmark_linked: "补搜带小黄车的对标",
  buyin_speech: "提取百应视频口播",
  benchmark_speech: "提取对标口播和逐句画面",
  buyin: stageLabels.buyin,
  benchmarks: stageLabels.benchmarks,
  analyze: stageLabels.analysis,
  generate: stageLabels.script,
  rewrite_candidate: "重写脚本候选",
};
const libraryNames: Record<string, string> = {
  script: "脚本库",
  creator: "达人库",
  memory: "团队记忆",
  hook: "爆款开头库",
};
function writingSourceLabel(counts?: Record<string, number>) {
  return Object.entries(libraryNames)
    .filter(([kind]) => (counts?.[kind] ?? 0) > 0)
    .map(([kind, name]) => `${name} ${counts?.[kind]} 条`)
    .join(" · ");
}

function eventLabel(data: EventData) {
  const msg = data.message || "";
  if (data.stage === "script.plan" && Array.isArray(data.steps)) {
    const items = data.steps
      .map((s) =>
        [libraryNames[s.library || ""] || s.library, s.query]
          .filter(Boolean)
          .join(" · "),
      )
      .filter(Boolean);
    return items.length ? [msg, ...items].join(" · ") : msg;
  }
  if (data.stage === "script.retrieve")
    return [
      msg,
      libraryNames[data.library || ""] || data.library,
      (data.count ?? 0) + " 条资料",
    ]
      .filter(Boolean)
      .join(" · ");
  if (data.stage === "script.tool")
    return [msg, data.name, data.sourceId].filter(Boolean).join(" · ");
  if (data.stage === "script.references") {
    const sources = writingSourceLabel(data.counts);
    return sources ? `${msg} · ${sources}` : "本稿没有匹配的写稿参考资料";
  }
  if (data.stage === "source.received")
    return (
      msg +
      " · " +
      (data.count ?? 0) +
      " 条记录，" +
      (data.leads ?? 0) +
      " 条线索"
    );
  if (data.stage === "source.verified" && (typeof data.checked === "number" || typeof data.cards === "number"))
    return [
      msg,
      "本次核验 " + (data.checked ?? data.count ?? 0) + " 条",
      "显示商品卡 " + (data.cards ?? 0) + " 条",
      typeof data.remaining === "number" ? "还可补查 " + data.remaining + " 条" : "",
    ]
      .filter(Boolean)
      .join(" · ");
  if (data.stage === "source.verified")
    return msg + " · " + (data.count ?? 0) + " 条有效记录";
  if (data.stage === "script.segment" && data.segment)
    return (
      msg + " · " + (data.segment.label || "段落 " + ((data.index ?? 0) + 1))
    );
  if (data.stage === "script.candidate.start")
    return `正在生成第 ${data.index ?? 1} / ${data.total ?? "?"} 份脚本候选`;
  if (data.stage === "script.candidate")
    return [
      data.title,
      data.status === "ready" ? "已生成" : data.error || "生成失败",
    ]
      .filter(Boolean)
      .join(" · ");
  if (data.stage === "script.candidates.done")
    return `已生成 ${data.count ?? 0} 份脚本候选`;
  return msg;
}

export function useRunStream(
  taskId: string,
  refresh: (
    action?: RunAction,
    ownSuccess?: boolean,
    continuedRunId?: string,
  ) => void,
  progressChanged?: () => void,
) {
  const [run, setRun] = useState<Run | null>(null),
    [display, setDisplay] = useState<Display | null>(null);
  const [history, setHistory] = useState(false);
  const [connecting, setConnecting] = useState(true),
    [error, setError] = useState(""),
    [attempt, setAttempt] = useState(0);
  const reload = useRef(refresh),
    startedHere = useRef<string | null>(null),
    attachments = useRef(0),
    starting = useRef(false),
    mounted = useRef(true);
  reload.current = refresh;
  const change = useRef(progressChanged);
  change.current = progressChanged;
  useEffect(() => {
    mounted.current = true;
    let live = true;
    const lookup = attachments.current;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 12_000);
    setConnecting(true);
    setError("");
    api
      .get<{ run: Run | null; recent?: Run | null }>(
        researchPath(taskId) + "/runs/active",
        controller.signal,
      )
      .then((r) => {
        if (!live || attachments.current !== lookup) return;
        const next = r.run || r.recent || null;
        setHistory(!r.run && !!r.recent);
        setRun(next);
        setDisplay(next ? initial(next) : null);
      })
      .catch((e) => {
        if (live && attachments.current === lookup) {
          setError(controller.signal.aborted ? "读取任务进度超时，请重试。" : errorText(e));
        }
      })
      .finally(() => {
        window.clearTimeout(timeout);
        if (live && attachments.current === lookup) setConnecting(false);
      });
    return () => {
      live = false;
      mounted.current = false;
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [taskId, attempt]);
  useEffect(() => {
    if (!run) return;
    const stream = new EventSource(
      researchPath(taskId) + "/runs/" + encodeURIComponent(run.id) + "/events",
    );
    let last = 0,
      terminal = false,
      closed = false;
    function receive(event: Event) {
      if (closed || !(event instanceof MessageEvent)) return;
      let data: EventData;
      try {
        data = JSON.parse(event.data) as EventData;
      } catch {
        return;
      }
      const cursor = Number(event.lastEventId);
      if (cursor > 0 && cursor <= last) return;
      if (cursor > 0) last = cursor;
      const type = event.type;
      if (type === "completed" || type === "error") {
        terminal = true;
        stream.close();
      }
      const label = eventLabel(data);
      if (data.stage === "speech.saved" && running(run?.status)) change.current?.();
      if (
        run?.action === "continue" &&
        running(run.status) &&
        (data.stage === "workflow.stage" ||
          data.stage === "workflow.checkpoint")
      )
        change.current?.();
      setDisplay((old) => {
        const prev = old || initial(run!);
        const next: Display = {
          ...prev,
          workflowStage:
            data.workflowStage === "complete"
              ? "script"
              : (data.workflowStage ?? prev.workflowStage),
          workflowStatus: data.workflowStatus ?? prev.workflowStatus,
          status:
            type === "completed"
              ? "completed"
              : type === "error"
                ? "error"
                : running(run?.status) ? "running" : prev.status,
          resultRevision: type === "completed" ? data.revision : prev.resultRevision,
          message: label || prev.message,
          reconnecting: false,
        };
        if (label && label !== prev.log.at(-1))
          next.log = [...prev.log.slice(-79), label];
        if (
          (data.stage === "evidence.video" || data.stage === "speech.video") &&
          data.completed != null &&
          data.total != null
        )
          next.progress = data.stage === "speech.video" ? speechProgress(data) :
            "视频分析 " + data.completed + " / " + data.total;
        if (data.stage === "speech.links.start" || data.stage === "speech.links")
          next.progress = "作品链接核对 " + (data.completed ?? 0) + " / " + (data.total ?? 0);
        if (data.stage === "speech.start") next.progress = speechProgress({completed: 0, total: data.total, succeeded: 0});
        if (data.draftIndex && data.total)
          next.progress = "脚本 " + data.draftIndex + " / " + data.total;
        if (
          (data.stage === "script.candidate.start" ||
            data.stage === "script.candidate") &&
          data.index &&
          data.total
        )
          next.progress = "脚本 " + data.index + " / " + data.total;
        if (data.stage === "script.start") next.writingSources = undefined;
        if (data.stage === "script.references") next.writingSources = writingSourceLabel(data.counts);
        if (data.stage === "script.draft" || data.stage === "script.segment") {
          const key = data.benchmarkId || String(data.draftIndex || 1);
          const oldDraft = prev.drafts[key] || {
            title: "",
            index: data.draftIndex || 1,
            benchmarkTitle: "",
            segments: {},
          };
          const draft = {
            ...oldDraft,
            title: data.title || oldDraft.title,
            benchmarkTitle: data.benchmarkTitle || oldDraft.benchmarkTitle,
          };
          if (data.segment && data.index != null)
            draft.segments = {
              ...oldDraft.segments,
              [data.index]: data.segment,
            };
          next.drafts = { ...prev.drafts, [key]: draft };
        }
        return next;
      });
      const own = startedHere.current === run!.id;
      if (terminal && (own || running(run!.status))) {
        if (own) startedHere.current = null;
        const continuation =
          type === "completed" ? data.continuedRunId : undefined;
        if (continuation) {
          setConnecting(true);
          setAttempt((n) => n + 1);
        }
        reload.current(run!.action, own && type === "completed", continuation);
      }
    }
    for (const type of ["start", "progress", "completed", "error"])
      stream.addEventListener(type, receive);
    stream.onopen = () => {
      if (closed) return;
      setDisplay((old) => (old ? { ...old, reconnecting: false } : old));
    };
    stream.onerror = (e) => {
      if (closed || e instanceof MessageEvent || terminal) return;
      if (stream.readyState === EventSource.CLOSED) {
        setDisplay((old) =>
          old
            ? {
                ...old,
                reconnecting: false,
                status: running(old.status) ? "error" : old.status,
              }
            : old,
        );
        if (running(run!.status)) {
          setError("事件连接已关闭，请重新连接以核对任务状态。");
          void api.get(researchPath(taskId) + "/runs/active").catch(() => undefined);
        }
        return;
      }
      setDisplay((old) => (old ? { ...old, reconnecting: true } : old));
    };
    return () => {
      closed = true;
      stream.close();
    };
  }, [taskId, run]);
  function attach(next: Run) {
    if (!mounted.current || next.taskId !== taskId) return;
    attachments.current++;
    startedHere.current = next.id;
    setError("");
    setHistory(false);
    setConnecting(false);
    setDisplay(initial(next));
    setRun(next);
  }
  async function start(
    task: Research,
    action: RunAction,
    rankingMetric?: RankingMetric,
    generation?: {
      benchmarkIds?: string[];
      candidateCount?: number;
      candidateId?: string;
      candidateReason?: string;
    },
    autoMode = false,
  ) {
    const canPreemptBenchmarkSpeech =
      display?.action === "benchmark_speech" &&
      (action === "continue" || action === "benchmarks");
    if (
      connecting ||
      starting.current ||
      (running(display?.status) && !canPreemptBenchmarkSpeech)
    )
      return;
    starting.current = true;
    setConnecting(true);
    setError("");
    try {
      const r = await api.post<{ run: Run }>(researchPath(task.id) + "/runs", {
        action,
        revision: task.revision,
        ...(action === "buyin" && rankingMetric ? { rankingMetric } : {}),
        ...((action === "generate" || action === "rewrite_candidate") ? generation : {}),
        ...(autoMode ? { autoMode: true } : {}),
      });
      attach(r.run);
    } catch (e) {
      if (mounted.current) setError(errorText(e));
    } finally {
      starting.current = false;
      if (mounted.current) setConnecting(false);
    }
  }
  return {
    display,
    history,
    error,
    start,
    attach,
    busy: connecting || running(display?.status),
    retry: () => {
      reload.current();
      setAttempt((n) => n + 1);
    },
  };
}

export function LiveProgress({
  state,
  stage,
}: {
  state: ReturnType<typeof useRunStream>;
  stage: Stage;
}) {
  const d = state.display;
  if (!d && !state.error) return null;
  const onStage =
    d?.action === "analyze"
      ? "analysis"
      : d?.action === "generate" || d?.action === "rewrite_candidate"
        ? "script"
        : d?.action === "carts"
          ? "discovery"
          : d?.action === "benchmark_carts" || d?.action === "benchmark_linked" || d?.action === "benchmark_speech" ? "benchmarks"
          : d?.action === "buyin_speech" ? "buyin" : d?.action;
  const previous =
    d && (state.history || (d.status === "error" && stage !== onStage));
  const content = (
    <section className="live-panel glass" aria-label="实时运行状态">
      <div className="live-title">
        <Radio size={18} />
        <h3>
          {d?.action === "carts"
            ? actions.carts
            : d
              ? actions[d.action] + "进度"
              : "运行进度"}
        </h3>
        {d && (
          <span className="pill">
            {d.reconnecting
              ? "正在重连"
              : {
                  queued: "排队中",
                  running: "执行中",
                  completed:
                    d.workflowStatus === "waiting"
                      ? "等待处理"
                      : d.action === "discovery"
                        ? "本轮采集结束"
                        : "已完成",
                  error: "执行失败",
                }[d.status]}
          </span>
        )}
      </div>
      {!previous && <Problem text={state.error} retry={state.retry} />}
      {d && (
        <>
          {d.status === "error" ? (
            <Problem text={d.message || "本次运行失败，请检查数据源后重试。"} />
          ) : (
            <p role="status">
              {d.progress ? d.progress + " · " : ""}
              {d.message || "正在读取事件…"}
            </p>
          )}
          {d.writingSources && <p className="hint">本稿写稿参考 · {d.writingSources}</p>}
          {d.log.length > 0 && (
            <details className="live-log">
              <summary>查看步骤记录</summary>
              <ol>
                {d.log.map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ol>
            </details>
          )}
          {Object.entries(d.drafts)
            .sort((a, b) => a[1].index - b[1].index)
            .map(([id, draft]) => (
              <div className="preview-script" key={id}>
                <h4>{draft.title || "脚本 " + draft.index}</h4>
                {draft.benchmarkTitle && (
                  <small>对标 · {draft.benchmarkTitle}</small>
                )}
                {Object.entries(draft.segments)
                  .sort(([a], [b]) => Number(a) - Number(b))
                  .map(([i, s]) => (
                    <article key={i}>
                      <b>{s.label || "片段 " + i}</b>
                      <p className="verbatim">{s.speech}</p>
                      {s.visual && <small>画面 · {s.visual}</small>}
                    </article>
                  ))}
              </div>
            ))}
        </>
      )}
    </section>
  );
  if (previous && d)
    return (
      <>
        <Problem text={state.error} retry={state.retry} />
        <details className="previous-run glass">
          <summary>上次运行记录 · {actions[d.action]}</summary>
          {content}
        </details>
      </>
    );
  return content;
}
