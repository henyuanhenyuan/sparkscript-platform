import { ArrowLeft, ChevronDown, Pencil } from "lucide-react";
import { Link } from "../core/router";
import * as client from "../core/api";
import type { ScriptRecord, Session } from "../core/types";
import {
  can,
  fmtDate,
  Header,
  isSafeFrameUrl,
  Loading,
  Problem,
  Source,
  useLoad,
  usePageRead,
} from "./shared";
import { HumanReview } from "./HumanReview";
import { ProductCards } from "./ProductCards";
import { publicWorkUrl } from "./buyinRankings";
import { scriptLabels } from "./libraryData";
import { StandardFrames } from "./StandardScriptReader";
import { SavedTemplateMapping } from "./TemplateMapping";
import { ScriptVersionComparison } from "./ScriptVersionComparison";
import { Fragment, useState } from "react";
const sectionNames = {
  opening: "开头",
  "point-1": "塑品卖点 1",
  "point-2": "塑品卖点 2",
  "point-3": "塑品卖点 3",
  closing: "结尾",
};

const referenceLibraries = {script: "脚本库", creator: "达人库", memory: "团队记忆", hook: "爆款开头库"};

function DraftReferences({ id }: { id: string }) {
  const result = usePageRead(id, (signal) => client.api.get<{
    stage: "writing" | "retrieved" | null;
    references: { id: string; kind: keyof typeof referenceLibraries; sourceId: string; title: string }[];
    benchmarkStructure?: { purpose: string; quote: string }[];
  }>(`/api/scripts/${encodeURIComponent(id)}/writing-references`, signal));
  if (result.error) return <Problem text={result.error} retry={result.reload} />;
  if (!result.data) return <Loading />;
  const { references, stage, benchmarkStructure = [] } = result.data;
  if (!references.length && !benchmarkStructure.length) return <p className="hint">本稿没有可查看的写稿资料记录。</p>;
  return <>
    {!!benchmarkStructure.length && <>
      <h3>对标口播结构</h3>
      <ol className="verbatim">{benchmarkStructure.map((beat, idx) => (
        <li key={`${idx}-${beat.purpose}-${beat.quote.slice(0, 24)}`}><b>{beat.purpose}</b> · {beat.quote}</li>
      ))}</ol>
    </>}
    {!!references.length && <>
      <p className="hint">{stage === "writing" ? "这些资料的摘录已传给初稿写稿模型。" : "这份历史稿保存了检索记录。"}</p>
      <ul className="verbatim">{references.map((r) => <li key={r.id}>{referenceLibraries[r.kind]} · {r.title}</li>)}</ul>
    </>}
  </>;
}

function ScriptContent({
  script: s,
  canReadStandards,
}: {
  script: ScriptRecord;
  canReadStandards: boolean;
}) {
  const [showReferences, setShowReferences] = useState(false);
  return (
    <section className="glass sheet">
      <div className="section-head">
        <h2>脚本正文</h2>
        <span className="hint">
          版本 {s.version} · {fmtDate(s.updatedAt)}
        </span>
      </div>
      {s.tags?.includes("研究生成") && (
        <details className="disclosure" onToggle={(event) => setShowReferences(event.currentTarget.open)}>
          <summary><ChevronDown size={15} aria-hidden="true" />初稿写稿参考</summary>
          {showReferences && <DraftReferences id={s.id} />}
        </details>
      )}
      {s.segments.map((part, i) => (
        <Fragment key={part.id || i}>
          {part.sectionId &&
            part.sectionId !== s.segments[i - 1]?.sectionId && (
              <h3 className="script-section-heading">
                {sectionNames[part.sectionId]}
              </h3>
            )}
          <article className="segment">
            <div className="rank">{String(i + 1).padStart(2, "0")}</div>
            <div>
              <h3>{part.label}</h3>
              {part.standardScriptId && (
                <small className="hint">
                  分镜 {i + 1} · {part.standardDocument} · {part.standardTitle}{" "}
                  · 原稿第 {part.sourceParagraph} 段
                </small>
              )}
              {part.speech && <p className="verbatim">{part.speech}</p>}
              {part.visual && <p className="shot">画面 · {part.visual}</p>}
              <SavedTemplateMapping part={part} canReadSource={canReadStandards} />
              {canReadStandards && isSafeFrameUrl(part.sourceFrameUrl) && (
                <>
                  <p className="hint">
                    任务视频截图
                    {part.sourceVideoTitle ? " · " + part.sourceVideoTitle : ""}
                    {part.sourceFrameIndex != null
                      ? " · 第 " + part.sourceFrameIndex + " 句"
                      : ""}
                  </p>
                  <div className="standard-frames">
                    <a
                      href={part.sourceFrameUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      <img src={part.sourceFrameUrl} loading="lazy" alt="任务视频截图" />
                    </a>
                  </div>
                  {part.sourceFrameText && (
                    <p className="hint">「{part.sourceFrameText}」</p>
                  )}
                </>
              )}
              {canReadStandards &&
                part.standardScriptId &&
                !!part.referenceImages?.length && (
                  <details>
                    <summary>标准稿参考图</summary>
                    <StandardFrames
                      id={part.standardScriptId}
                      files={part.referenceImages}
                      paragraph={part.sourceParagraph}
                    />
                  </details>
                )}
            </div>
          </article>
        </Fragment>
      ))}
      {!!s.references?.length && (
        <div className="sources">
          <h3>引用来源</h3>
          {s.references.map((r, i) => {
            const work = r.officialRowId
              ? publicWorkUrl({url: r.workUrl ?? null, evidenceType: "official_report_row", linkStatus: r.linkStatus})
              : r.url;
            return (
            <div
              key={i}
              className={r.productCards ? "script-reference" : undefined}
            >
              {r.officialRowId ? (
                <>
                  <strong>{r.name}</strong>
                  <div className="actions">
                    {work ? <Source url={work}>打开视频</Source> : <small>作品链接待补</small>}
                    <Source url={r.sourceUrl}>官方榜单来源</Source>
                  </div>
                </>
              ) : <Source url={r.url}>{r.name}</Source>}
              {(r.productCards || r.cardChecked) && (
                <ProductCards
                  explicitLinks={r.scope === "本稿对标及首尾原话"}
                  cards={r.productCards}
                  checked={r.cardChecked}
                  platform={r.platform}
                  videoUrl={work}
                />
              )}
            </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

export function ScriptPage({
  id,
  session,
  embedded = false,
}: {
  id: string;
  session: Session;
  embedded?: boolean;
}) {
  const result = useLoad(id, () => client.getScriptDetail(id));
  if (!result.data)
    return result.error ? (
      <Problem text={result.error} retry={result.reload} />
    ) : (
      <Loading />
    );
  const s = result.data.script;
  return (
    <>
      {!embedded && (
        <Link className="back" to="/knowledge/scripts">
          <ArrowLeft size={15} />
          脚本库
        </Link>
      )}
      {!embedded && (
        <Header
          title={s.title}
          action={
            can(session, "script.create") && (
              <Link
                className="button"
                to={"/knowledge/scripts/" + encodeURIComponent(id) + "/edit"}
              >
                <Pencil size={15} />
                编辑脚本
              </Link>
            )
          }
          detail={[
            s.product,
            s.creator,
            "版本 " + s.version,
            scriptLabels[s.status],
          ]
            .filter(Boolean)
            .join(" · ")}
        />
      )}
      <ScriptContent script={s} canReadStandards={can(session, "task.read")} />
      {session.roles.some(role => role === "root" || role === "boss") && (
        <ScriptVersionComparison key={s.id} script={s} versions={result.data.versions} />
      )}
      {can(session, "script.business_review") && (
        <HumanReview
          key={s.id + ":" + s.version}
          segments={s.segments}
          lockedSegmentIds={
            s.lockedSegmentIds ??
            s.sentenceLocks?.map((entry) => entry.segmentId)
          }
          scriptId={s.id}
          displayedVersion={s.version}
          legacyCanApprove={can(session, "script.approve")}
          onChanged={result.reload}
        />
      )}
    </>
  );
}
