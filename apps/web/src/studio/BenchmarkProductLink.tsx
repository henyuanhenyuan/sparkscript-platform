import { useState, type FormEvent } from "react";
import { research, type Research, type Video } from "./researchApi";
import { Field, value } from "./shared";
import type { Save } from "./SourceVideos";

export function BenchmarkProductLink({task, video, save, busy}: {
  task: Research;
  video: Video;
  save: Save;
  busy: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    const url = value(fields, "productUrl");
    const title = value(fields, "productTitle");
    if (url === video.url) {
      setError("这里需要商品详情链接，请从该作品关联的商品页复制。");
      return;
    }
    setError("");
    await save(async () => {
      const updated = await research.act(task, "import/benchmarks", {
        productLinksOnly: true,
        sourceUrl: video.url,
        rows: [{url: video.url, productCards: [{url, ...(title ? {title} : {})}]}],
      });
      setEditing(false);
      return updated;
    });
  }
  return editing ? (
    <form className="editor" onSubmit={submit}>
      <p className="hint">从这条作品的商品卡或发布者附链打开商品详情，复制地址。保存后标记为人工报告链接。</p>
      <Field label="商品详情链接"><input name="productUrl" type="url" pattern="https?://.+" required placeholder="https://" /></Field>
      <Field label="商品名称（选填）"><input name="productTitle" maxLength={600} /></Field>
      {error && <p role="alert">{error}</p>}
      <div className="actions">
        <button type="submit" disabled={busy}>保存商品链接</button>
        <button type="button" disabled={busy} onClick={() => {setError(""); setEditing(false);}}>取消</button>
      </div>
    </form>
  ) : <button type="button" disabled={busy} onClick={() => setEditing(true)}>补录商品链接</button>;
}
