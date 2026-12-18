import { useEffect, useRef, useState, type FormEvent } from "react";
import { v4 as uuidv4 } from "uuid";
import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  ArrowUpRight,
  Plus,
  Save,
  Trash2,
} from "lucide-react";
import { api, ApiError, getScriptDetail } from "../core/api";
import { Link, useRouter } from "../core/router";
import type { ScriptRecord, Session } from "../core/types";
import { can, Field, Header, isSafeFrameUrl, Loading, Problem, useAction, useLoad } from "./shared";
import { SavedTemplateMapping } from "./TemplateMapping";
import {
  draftChanges,
  draftFrom,
  moveSegment,
  hasBenchmarkTemplate,
  newSegment,
  type DraftSegment,
  type ScriptDraft,
} from "./scriptDraft";

const libraryPath = "/knowledge/scripts";
const scriptHref = (id: string) =>
  libraryPath + "/" + encodeURIComponent(id);

function ScriptForm({
  script,
  reload,
  session,
}: {
  script?: ScriptRecord;
  reload?: () => void;
  session?: Session;
}) {
  const { navigate } = useRouter();
  const [base] = useState(() => draftFrom(script)),
    [draft, setDraft] = useState<ScriptDraft>(base);
  const [conflict, setConflict] = useState(false),
    [remove, setRemove] = useState<number | null>(null);
  const nextKey = useRef(base.segments.length),
    live = useRef(true),
    action = useAction();
  const [requestId] = useState(() => uuidv4());
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const changes = draftChanges(draft, base),
    dirty = Object.keys(changes).length > 0;
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  const back = script ? scriptHref(script.id) : libraryPath;
  const mapped = script?.segments.some((row) => row.templateMapping);
  const template = Boolean(mapped || hasBenchmarkTemplate(script));
  const standard = script?.segments[0]?.standardScriptId;
  const locked = new Set(
    script?.lockedSegmentIds ?? script?.sentenceLocks?.map((l) => l.segmentId),
  );
  const canReadFrames = !!script && !!session && can(session, "task.read");
  function field(key: "title" | "product" | "creator", value: string) {
    setDraft((old) => ({ ...old, [key]: value }));
  }
  function updatePart(key: number, change: Partial<DraftSegment>) {
    setDraft((old) => ({
      ...old,
      segments: old.segments.map((s) =>
        s.key === key ? { ...s, ...change } : s,
      ),
    }));
  }
  function reorder(from: number, to: number) {
    setDraft((old) => ({
      ...old,
      segments: moveSegment(old.segments, from, to),
    }));
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    await action.run(async () => {
      if ((!script || changes.title !== undefined) && !draft.title.trim())
        throw Error("请填写脚本标题。");
      if ((!script || changes.product !== undefined) && !draft.product.trim())
        throw Error("请填写所属商品。");
      if (!script || changes.segments) {
        for (const [i, s] of draft.segments.entries()) {
          const prior = script ? base.segments[s.key] : undefined;
          if ((!prior || prior.label !== s.label) && !s.label.trim())
            throw Error("请填写第 " + (i + 1) + " 段的名称。");
          if (template && !mapped && prior?.speech.trim() && !s.speech.trim())
            throw Error("请填写第 " + (i + 1) + " 段的脚本文案。");
          const changedContent = !prior || prior.speech !== s.speech || prior.visual !== s.visual;
          if (!mapped && changedContent && !s.speech.trim() && !s.visual.trim())
            throw Error("请为第 " + (i + 1) + " 段填写文案或画面。");
        }
      }
      try {
        const result = script
          ? await api.patch<{ script: ScriptRecord }>(
              "/api/scripts/" + encodeURIComponent(script.id) + "/content",
              { expectedVersion: script.version, ...changes },
            )
          : await api.post<{ script: ScriptRecord }>("/api/scripts/library", {
              ...draftChanges(draft),
              requestId,
            });
        if (live.current)
          navigate(scriptHref(result.script.id), { replace: true });
      } catch (error) {
        if (error instanceof ApiError && error.status === 409 && live.current)
          setConflict(true);
        throw error;
      }
    });
  }
  return (
    <>
      <Link className="back" to={back}>
        <ArrowLeft size={15} />
        {script ? "返回脚本详情" : "返回脚本库"}
      </Link>
      <Header
        title={script ? "编辑脚本" : "新建脚本"}
        detail={
          script
            ? "正在编辑版本 " +
              script.version +
              "。保存后将生成一个待确认的新版本。"
            : "填写脚本资料与分段内容，保存后可在脚本库查看。"
        }
      />
      <form onSubmit={submit} className="script-form">
        <fieldset disabled={action.pending} className="sheet glass">
          <legend>脚本资料</legend>
          <div className="form-grid">
            <Field label="脚本标题" wide>
              <input
                required={!script || changes.title !== undefined}
                name="title"
                maxLength={160}
                value={draft.title}
                onChange={(e) => field("title", e.target.value)}
              />
            </Field>
            <Field label="所属商品">
              <input
                required={!script || changes.product !== undefined}
                name="product"
                value={draft.product}
                maxLength={160}
                onChange={(e) => field("product", e.target.value)}
              />
            </Field>
            <Field label="达人（选填）">
              <input
                name="creator"
                value={draft.creator}
                maxLength={80}
                onChange={(e) => field("creator", e.target.value)}
              />
            </Field>
          </div>
        </fieldset>
        <section className="glass sheet">
          <div className="section-head">
            <h2>
              脚本段落 <small>{draft.segments.length}</small>
            </h2>
            {template ? (
              <span className="pill">{mapped || standard ? "标准成稿逐行结构" : "固定五段模板"}</span>
            ) : (
              <button
                type="button"
                disabled={action.pending || draft.segments.length >= 80}
                onClick={() => {
                  const row = newSegment(nextKey.current++);
                  setDraft((old) => ({
                    ...old,
                    segments: [...old.segments, row],
                  }));
                }}
              >
                <Plus size={15} />
                添加段落
              </button>
            )}
          </div>
          {draft.segments.map((part, i) => {
            const original = standard || mapped ? script?.segments[i] : undefined;
            const frame = part.id
              ? script?.segments.find((row) => row.id === part.id)
              : undefined;
            const isLocked = (!!part.id && locked.has(part.id)) || !!original?.benchmarkBoundary;
            const visualOnly = original?.mode === "画面";
            return (
              <fieldset
                key={part.key}
                className="script-part"
                disabled={action.pending}
              >
                <legend>第 {i + 1} 段</legend>
                <div className="part-toolbar">
                  {original?.standardScriptId && <small>{original.standardTitle} · {original.sourceSection} · 原稿第 {original.sourceParagraph ?? original.sourceLine} 段</small>}
                  {isLocked && <small>已锁定</small>}
                  {!template && (
                    <>
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={"第 " + (i + 1) + " 段上移"}
                        disabled={i === 0}
                        onClick={() => reorder(i, i - 1)}
                      >
                        <ArrowUp size={15} />
                      </button>
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={"第 " + (i + 1) + " 段下移"}
                        disabled={i === draft.segments.length - 1}
                        onClick={() => reorder(i, i + 1)}
                      >
                        <ArrowDown size={15} />
                      </button>
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={"删除第 " + (i + 1) + " 段"}
                        disabled={isLocked || draft.segments.length === 1}
                        onClick={() => setRemove(part.key)}
                      >
                        <Trash2 size={15} />
                      </button>
                    </>
                  )}
                </div>
                {remove === part.key && (
                  <div className="inline-confirm">
                    从本稿移除第 {i + 1} 段？
                    <button type="button" onClick={() => setRemove(null)}>
                      取消
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setDraft((old) => ({
                          ...old,
                          segments: old.segments.filter(
                            (s) => s.key !== part.key,
                          ),
                        }));
                        setRemove(null);
                      }}
                    >
                      移除段落
                    </button>
                  </div>
                )}
                {canReadFrames && frame?.sourceFrameUrl && (
                  <div className="source-frame">
                    <p className="hint">
                      任务视频截图
                      {frame.sourceVideoTitle ? " · " + frame.sourceVideoTitle : ""}
                      {frame.sourceFrameIndex != null
                        ? " · 第 " + frame.sourceFrameIndex + " 句"
                        : ""}
                    </p>
                    <div className="standard-frames">
                      {isSafeFrameUrl(frame.sourceFrameUrl) && (
                        <a
                          href={frame.sourceFrameUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          <img src={frame.sourceFrameUrl} loading="lazy" alt="任务视频截图" />
                        </a>
                      )}
                    </div>
                    {frame.sourceFrameText && (
                      <p className="hint">「{frame.sourceFrameText}」</p>
                    )}
                  </div>
                )}
                {original?.templateMapping && <SavedTemplateMapping
                  part={{ ...original, speech: part.speech, visual: part.visual }} canReadSource />}
                <div className="form-grid">
                  <Field label="段落名称">
                    <input
                      value={part.label}
                      readOnly={isLocked || template}
                      required={!script || base.segments[part.key]?.label !== part.label}
                      maxLength={120}
                      onChange={(e) =>
                        updatePart(part.key, { label: e.target.value })
                      }
                    />
                  </Field>
                  <Field label="表现方式">
                    <input
                      value={part.mode}
                      readOnly={isLocked || Boolean(standard || mapped)}
                      maxLength={120}
                      placeholder="例如口播、画外音"
                      onChange={(e) =>
                        updatePart(part.key, { mode: e.target.value })
                      }
                    />
                  </Field>
                  {!visualOnly && <Field label="文案" wide>
                    <textarea
                      value={part.speech}
                      readOnly={isLocked}
                      maxLength={12000}
                      rows={3}
                      placeholder={mapped ? "口播待补" : undefined}
                      onChange={(e) =>
                        updatePart(part.key, { speech: e.target.value })
                      }
                    />
                  </Field>}
                  <Field label="画面" wide>
                    <textarea
                      value={part.visual}
                      readOnly={isLocked}
                      maxLength={6000}
                      rows={2}
                      placeholder={mapped ? "画面说明待补" : undefined}
                      onChange={(e) =>
                        updatePart(part.key, { visual: e.target.value })
                      }
                    />
                  </Field>
                </div>
              </fieldset>
            );
          })}
        </section>
        <Problem text={action.error} />
        {conflict && script && (
          <section className="conflict-note">
            <p>
              当前输入仍在表单中。可在新窗口核对最新稿，再决定是否替换本页内容。
            </p>
            <div className="actions">
              <a
                className="source"
                href={back}
                target="_blank"
                rel="noopener noreferrer"
              >
                查看已保存版本
                <ArrowUpRight size={14} />
              </a>
              <button type="button" disabled={action.pending} onClick={reload}>
                用最新版本替换表单
              </button>
            </div>
          </section>
        )}
        <div className="actions">
          <button
            className="primary"
            disabled={action.pending || (!!script && !dirty)}
          >
            <Save size={15} />
            {action.pending ? "保存中…" : script ? "保存修改" : "创建脚本"}
          </button>
          <button
            type="button"
            disabled={action.pending}
            onClick={() => {
              if (!dirty || window.confirm("当前修改尚未保存，确定放弃并返回吗？")) {
                navigate(back);
              }
            }}
          >
            {dirty ? "放弃修改" : "取消"}
          </button>
        </div>
      </form>
    </>
  );
}

export function EditScriptPage({ id, session }: { id: string; session?: Session }) {
  const result = useLoad(id, () => getScriptDetail(id));
  if (result.error)
    return <Problem text={result.error} retry={result.reload} />;
  if (!result.data) return <Loading />;
  return (
    <ScriptForm
      key={result.data.script.id + "-" + result.data.script.version}
      script={result.data.script}
      reload={result.reload}
      session={session}
    />
  );
}
export function NewScriptPage() {
  return <ScriptForm />;
}
