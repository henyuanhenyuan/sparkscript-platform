import type { Research } from "./researchApi";
import { rankingRows, publicWorkUrl } from "./buyinRankings";
import { videoSellingPoints } from "./videoSellingPoints";
import { Source } from "./shared";
import { SpeechSlices } from "./SpeechSlices";
import { BenchmarkTranscript } from "./BenchmarkTranscript";
import type { Save } from "./SourceVideos";

export function AnalysisOriginals({ task, save, busy = false }: {
  task: Research; save?: Save; busy?: boolean;
}) {
  const rows = task.analysisVideos ?? rankingRows(task);
  if (!rows.length) return null;
  const available = rows.filter((row) => row.transcript?.trim()).length;
  return (
    <section className="sources" aria-label="逐视频卖点与原文">
      <h3>逐视频卖点与原文</h3>
      <p className="hint">已取得原文 {available}/{rows.length} 条。每条视频内的卖点按原文首次提及的顺序列出。</p>
      {rows.map((video, index) => {
        const transcript = video.transcript ?? "";
        const points = videoSellingPoints(video.id, transcript, task.points);
        const rank = video.gmvRank ?? (task.analysisVideos ? undefined : index + 1);
        return (
          <details className="disclosure" key={video.id}>
            <summary>{rank === undefined ? video.title : `${rank}. ${video.title}`}</summary>
            <div className="video-body">
              <div className="actions">
                <Source url={publicWorkUrl(video)}>打开视频</Source>
                <Source url={video.productUrl}>商品链接</Source>
                <Source url={video.sourceUrl}>采集来源</Source>
              </div>
              <h4>视频内卖点讲述顺序</h4>
              {points.length ? <ol>{points.map(point => <li key={point.label}>{point.label}</li>)}</ol>
                : <p className="hint">{transcript ? "尚无已核实的卖点提炼结果。" : "等待视频原文。"}</p>}
              <h4>{video.transcriptBy ? "已校对视频原文" : "完整视频原文"}</h4>
              {transcript ? <p className="verbatim">{transcript}</p>
                : <p className="hint">{video.speech?.status === "no_speech" ? "原视频经核验无口播。可人工补充原文。" : video.speech?.message || "缺少原始字幕或转写。可人工补充原文。"}</p>}
              {save && <BenchmarkTranscript task={task} video={video} save={save} busy={busy} analysis />}
              {video.douyinText && <details>
                <summary>抖音官方作品文本</summary>
                <p className="verbatim">{video.douyinText}</p>
              </details>}
              <SpeechSlices taskId={task.id} video={video} />
            </div>
          </details>
        );
      })}
    </section>
  );
}
