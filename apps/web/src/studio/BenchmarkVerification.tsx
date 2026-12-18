import { useEffect, useRef, useState, type FormEvent } from "react";
import type { Video } from "./researchApi";
import { ProductCards } from "./ProductCards";
import { Problem, Source } from "./shared";

const shareableCriteria = new Set(["同品类", "同卖点", "非直播切片", "非信息流广告"]);

function missingItems(video: Video): string[] {
  const items = [...(video.eligibilityMissing ?? [])];
  if (
    !video.selfReference &&
    (video.cartSelectionStatus === "missing" || video.cartSelectionStatus === "different") &&
    !items.includes("抖音商品链接")
  ) {
    items.push("抖音商品链接");
  }
  return items;
}

export function BenchmarkVerification({
  rows, selectedCount, notes, busy, error, updateNotes, uncheck, close, confirm,
}: {
  rows: Video[];
  selectedCount: number;
  notes: Record<string, string>;
  busy: boolean;
  error: string;
  updateNotes: (notes: Record<string, string>) => void;
  uncheck: (id: string) => void;
  close: () => void;
  confirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const fields = useRef(new Map<string, HTMLTextAreaElement>());
  const [sharedNote, setSharedNote] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const [showMissing, setShowMissing] = useState(false);
  const outstanding = rows.filter((row) => !notes[row.id]?.trim());
  const canShare = outstanding.filter((video) => {
    const missing = missingItems(video);
    return missing.length > 0 && missing.every((criterion) => shareableCriteria.has(criterion));
  });

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !selectedCount) return;
    if (outstanding.length) {
      setShowMissing(true);
      fields.current.get(outstanding[0].id)?.focus();
      return;
    }
    setSubmitted(true);
    confirm();
  }

  return (
    <dialog className="benchmark-verification" ref={dialog} aria-labelledby="benchmark-verification-title"
      onCancel={(event) => { event.preventDefault(); if (!busy) close(); }}>
      <form onSubmit={submit}>
        <header>
          <h2 id="benchmark-verification-title">核验已选对标</h2>
          <p className="hint">打开作品查看缺项，填写实际核验依据。暂不采用的作品可取消勾选。</p>
        </header>
        <div className="benchmark-verification-body">
          {canShare.length > 1 && (
            <div className="editor">
              <label>
                共用核验依据
                <textarea maxLength={600} value={sharedNote} disabled={busy}
                  onChange={(event) => setSharedNote(event.target.value)}
                  placeholder="多条作品的品类、卖点或作品类型使用相同依据时，可以一次填写。" />
              </label>
              <button type="button" disabled={busy || !sharedNote.trim()}
                onClick={() => updateNotes(Object.fromEntries(canShare.map(({ id }) => [id, sharedNote.trim()])))}>
                应用到 {canShare.length} 条
              </button>
            </div>
          )}
          {rows.map((video) => (
            <article key={video.id} data-video-id={video.id}>
              <div className="section-head">
                <h3>{video.title}</h3>
                <button type="button" disabled={busy} onClick={() => uncheck(video.id)}>取消勾选</button>
              </div>
              <p className="hint">
                待核验 · {missingItems(video).join("、") || "历史候选缺少筛选记录"}
              </p>
              <Source url={video.url}>打开作品</Source>
              <ProductCards explicitLinks cards={video.productCards} platform={video.platform} videoUrl={video.url}
                checked={video.cardChecked} anchorLookupComplete={video.anchorLookupComplete || !!video.cartCheckedAt} />
              <label>
                核验依据
                <textarea maxLength={600} value={notes[video.id] || ""} disabled={busy}
                  aria-invalid={showMissing && !notes[video.id]?.trim() ? true : undefined}
                  ref={(element) => {
                    if (element) fields.current.set(video.id, element);
                    else fields.current.delete(video.id);
                  }}
                  onChange={(event) => updateNotes({ [video.id]: event.target.value })} />
              </label>
            </article>
          ))}
        </div>
        <footer>
          <p className="hint" aria-live="polite">
            {selectedCount ? `已选 ${selectedCount} 条 · ${outstanding.length} 条待填写核验依据` : "至少勾选一条作品后可继续。"}
          </p>
          {showMissing && outstanding.length > 0 &&
            <Problem text={`请填写剩余 ${outstanding.length} 条的核验依据，或取消勾选这些作品。`} />}
          {submitted && <Problem text={error} />}
          <div className="actions">
            <button type="button" disabled={busy} onClick={close}>返回候选</button>
            <button type="submit" className="primary" disabled={busy || !selectedCount}>
              {busy ? "正在保存…" : `确认保留 ${selectedCount} 条并继续`}
            </button>
          </div>
        </footer>
      </form>
    </dialog>
  );
}
