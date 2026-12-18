import { Search } from "lucide-react";
import { Source } from "./shared";
import type { Research } from "./researchApi";
import { benchmarkPending, cartCounts, isDouyinVideo } from "./cartCounts";

export function CartCheck({
  task,
  busy,
  write,
  check,
}: {
  task: Research;
  busy: boolean;
  write: boolean;
  check: () => void;
}) {
  const counts = cartCounts([
    ...(task.sourceReports?.discovery?.leads || []),
    ...task.discovery.sample,
  ]);
  if (!counts.total) return null;
  return (
    <section className="cart-check" aria-label="抖音小黄车核验">
      <div className="section-head">
        <div>
          <h3>抖音小黄车</h3>
          <small>按本期展示的抖音线索与样本去重</small>
          <p aria-live="polite">
            已挂车 {counts.found} 条 · 已查未显示商品卡 {counts.empty} 条 · 待查{" "}
            {counts.pending} 条
          </p>
        </div>
        {write && (
          <button disabled={busy || !counts.actionable} onClick={check}>
            <Search size={15} />
            补查小黄车
          </button>
        )}
      </div>
      {counts.pending > counts.actionable && (
        <small>
          其中 {counts.pending - counts.actionable}{" "}
          条尚缺抖音作品号，补充作品详情链接后可核验。
        </small>
      )}
    </section>
  );
}

export function BenchmarkCartCheck({task, busy, write, check, findLinked, selectionChanged}: {
  task: Research;
  busy: boolean;
  write: boolean;
  check: () => void;
  findLinked: () => void;
  selectionChanged: boolean;
}) {
  const pending = benchmarkPending(task);
  const replaceable = benchmarkPending(task, "benchmark_linked");
  const receipt = task.sourceReports?.benchmarks?.cartLookup;
  const replacements = task.sourceReports?.benchmarks?.linkedReplacement;
  const domestic = task.benchmarks.some(v => isDouyinVideo(undefined, v.url));
  if (!domestic && !replaceable && !replacements) return null;
  return (
    <section className="cart-check" aria-label="对标作品小黄车核验">
      {domestic && <div className="section-head">
        <div>
          <h3>本期对标小黄车</h3>
          <p role="status">{pending === null
            ? "待查数量尚未返回。"
            : pending ? "本期有 " + pending + " 条抖音作品可补查商品卡。"
              : "本期暂无可补查商品卡的抖音作品。"}</p>
        </div>
        {write && <button type="button" disabled={busy || !pending} onClick={check}>
          <Search size={15} />补查本期小黄车
        </button>}
      </div>}
      {receipt && <details className="disclosure">
        <summary>上次补查 · 核验 {receipt.checked} 条，显示商品卡 {receipt.withCards} 条</summary>
        <p>本次请求 {receipt.requested} 条，实际查询 {receipt.attempted} 条，结束时还可补查 {receipt.remaining} 条。</p>
        {receipt.warnings?.map((warning, i) => <p key={i}>{warning}</p>)}
      </details>}
      {replaceable !== null && <div className="section-head">
        <div>
          <h3>补搜带商品卡的作品</h3>
          <p role="status">{selectionChanged
            ? "有尚未提交的勾选，请先确认保留，或撤回本次勾选再补搜。"
            : replaceable
              ? "本期有 " + replaceable + " 条缺少商品链接且未经人工处理的作品可替换。找到带小黄车的新对标后才补位。"
              : "本期没有可替换的未处理作品。"}</p>
        </div>
        {write && <button type="button" disabled={busy || !replaceable || selectionChanged} onClick={findLinked}>
          <Search size={15} />补搜带小黄车的对标
        </button>}
      </div>}
      {replacements && <details className="disclosure">
        <summary>上次补搜 · 已替换 {replacements.replaced} 条，还可补位 {replacements.remaining} 条</summary>
        {replacements.pairs.map((pair) => <p key={pair.oldId}>
          <Source url={pair.oldUrl}>原对标作品</Source> → <Source url={pair.newUrl}>带小黄车的新对标</Source>
        </p>)}
        {!replacements.replaced && <p>未取得符合条件的新作品，已保留原名单。</p>}
        {replacements.warnings?.map((warning, i) => <p key={i}>{warning}</p>)}
      </details>}
    </section>
  );
}
