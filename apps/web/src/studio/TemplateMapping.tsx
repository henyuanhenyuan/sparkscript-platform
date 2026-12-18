import { useState } from "react";
import type { Segment, TemplateMapping, TemplateSlice } from "../core/types";
import { researchPath } from "./researchApi";
import "./standardScripts.css";

const sections = {
  opening: "开头",
  "point-1": "塑品卖点 1",
  "point-2": "塑品卖点 2",
  "point-3": "塑品卖点 3",
  closing: "结尾",
};

const clock = (ms: number) => {
  const seconds = Math.floor(ms / 1000);
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
};
const clipLabel = (clip: TemplateSlice) =>
  `第 ${clip.index} 句 · ${clock(clip.startMs)}–${clock(clip.endMs)}`;
const frameUrl = (taskId: string, benchmarkId: string, index: number) =>
  researchPath(taskId) + "/speech/" + encodeURIComponent(benchmarkId) + "/frames/" + index;

function TemplateFrame({ taskId, benchmarkId, clip }: {
  taskId: string;
  benchmarkId: string;
  clip: TemplateSlice;
}) {
  const [missing, setMissing] = useState(false);
  const src = frameUrl(taskId, benchmarkId, clip.index);
  if (missing) return <small className="hint">{clipLabel(clip)}原片截图暂不可用</small>;
  return <div className="standard-frames">
    <a className="source" href={src} target="_blank" rel="noopener noreferrer">
      <img src={src} loading="lazy" alt={clipLabel(clip) + "原片截图"} onError={() => setMissing(true)} />
    </a>
  </div>;
}

export function SavedTemplateMapping({ part, canReadSource }: { part: Segment; canReadSource: boolean }) {
  const mapping = part.templateMapping;
  if (!mapping) return null;
  return <div>
    <small className="hint">{mapping.templateTitle} · {sections[mapping.section]} · 标准稿第 {mapping.paragraph} 段</small>
    {mapping.speechSource && <p className="hint">引用口播 · {clipLabel(mapping.speechSource)}</p>}
    {canReadSource && mapping.visualSource && <TemplateFrame
      taskId={mapping.taskId} benchmarkId={mapping.benchmarkId} clip={mapping.visualSource} />}
    {!(part.speech || "").trim() && part.mode === "口播" && <p className="hint">文案待补</p>}
    {!(part.visual || "").trim() && <p className="hint">画面说明待补</p>}
  </div>;
}
