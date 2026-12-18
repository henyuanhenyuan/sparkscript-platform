import { useState, type FormEvent } from "react";
import { api } from "../core/api";
import { researchPath, type Research } from "./researchApi";
import type { Save } from "./SourceVideos";
import { Field } from "./shared";

export function BenchmarkTranscript({ task, video, save, busy, analysis = false }: {
  task: Research;
  video: { id: string; transcript?: string | null; openingText?: string };
  save: Save; busy: boolean; analysis?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const transcript = String(new FormData(e.currentTarget).get("transcript") || "").trim();
    if (!transcript) return;
    await save(async () => {
      const updated = await api.patch<Research>(
        researchPath(task.id) + (analysis ? "/videos/" : "/benchmarks/") +
          encodeURIComponent(video.id) + "/transcript",
        { revision: task.revision, transcript },
      );
      setEditing(false);
      return updated;
    });
  }
  return editing ? (
    <form className="editor" onSubmit={submit}>
      <Field label="视频口播原文">
        <textarea name="transcript" rows={5} required maxLength={240000}
          defaultValue={video.transcript || ""} disabled={busy} />
      </Field>
      {!analysis && (video.openingText || task.acceptedIds.includes(video.id)) &&
        <p className="hint">修改后需重新核对这条视频的首尾和采用结果。已有稿件可在脚本库查看。</p>}
      <div className="actions">
        <button type="submit" disabled={busy}>保存原文</button>
        <button type="button" disabled={busy} onClick={() => setEditing(false)}>取消</button>
      </div>
    </form>
  ) : <button type="button" disabled={busy} onClick={() => setEditing(true)}>
    {analysis ? (video.transcript ? "校对商品视频原文" : "人工补充商品视频原文")
      : (video.transcript ? "校对口播原文" : "补充口播原文")}
  </button>;
}
