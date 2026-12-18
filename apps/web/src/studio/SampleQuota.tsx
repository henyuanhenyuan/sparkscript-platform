import type { Research } from "./researchApi";
import { sampleBalance } from "./sampleBalance";
import { VideoList } from "./SourceVideos";

export function SampleQuota({ task }: { task: Research }) {
  const {
    rows,
    high,
    ordinary,
    highTarget,
    ordinaryTarget,
    missingHigh,
    missingOrdinary,
    ready,
  } = sampleBalance(task.discovery, task.sampleSize);
  const groups = [
    {
      label: "高赞组",
      range: "点赞 ≥ 5,000",
      count: high,
      target: highTarget,
      missing: missingHigh,
    },
    {
      label: "普通组",
      range: "点赞 < 5,000",
      count: ordinary,
      target: ordinaryTarget,
      missing: missingOrdinary,
    },
  ];
  return (
    <section className="sample-quota" aria-label="均衡样本进度">
      <div className="section-head">
        <div>
          <h3>均衡样本进度</h3>
          <p>
            {highTarget === ordinaryTarget
              ? "高赞与普通视频的目标各为 50%。"
              : "历史任务的样本目标为奇数，高赞组多取 1 条。"}
            已选 {rows.length} / {highTarget + ordinaryTarget} 条。
          </p>
        </div>
        <span className="pill">{ready ? "两组配额已满" : "待补齐"}</span>
      </div>
      <div className="sample-groups">
        {groups.map((g) => (
          <div key={g.label}>
            <strong>
              {g.label} <small>{g.range}</small>
            </strong>
            <progress
              aria-label={g.label + "采样进度"}
              value={g.count}
              max={Math.max(1, g.target)}
            />
            <small>
              已选 {g.count} / {g.target} 条 ·{" "}
              {g.missing ? "还缺 " + g.missing + " 条" : "已满"}
            </small>
          </div>
        ))}
      </div>
      {!!rows.length && (
        <details className="disclosure">
          <summary>查看均衡样本明细（{rows.length} 条）</summary>
          <VideoList videos={rows} />
        </details>
      )}
    </section>
  );
}
