import { useState, type SyntheticEvent } from "react";
import { Film, Play } from "lucide-react";
import { researchPath, type SpeechSlice, type Video } from "./researchApi";
import { Problem } from "./shared";

function timestamp(milliseconds: number) {
  const total = Math.floor(milliseconds / 1000);
  return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0") +
    "." + String(milliseconds % 1000).padStart(3, "0");
}

function SlicePlayer({ base, line }: { base: string; line: SpeechSlice }) {
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const start = line.startMs / 1000;
  const end = line.endMs / 1000;
  const src = base + "/video#t=" + start + "," + end;
  function stopAtEnd(event: SyntheticEvent<HTMLVideoElement>) {
    if (event.currentTarget.currentTime >= end) event.currentTarget.pause();
  }
  return <><video key={attempt} className="slice-player" controls autoPlay playsInline preload="metadata"
    aria-label={"播放第 " + line.index + " 句"}
    src={src}
    onPlay={(event) => {
      const player=event.currentTarget;
      if (player.currentTime < start || player.currentTime >= end) player.currentTime=start;
    }}
    onTimeUpdate={stopAtEnd}
    onError={() => setFailed(true)} />
    {failed && <Problem text="这句暂时无法播放。" retry={() => {
      setFailed(false);
      setAttempt((n) => n + 1);
    }} />}
  </>;
}

export function SpeechSlices({ taskId, video, index }: {
  taskId: string;
  video: Pick<Video, "id" | "speech" | "transcript" | "transcriptBy">;
  index?: number;
}) {
  const [active,setActive]=useState<number>();
  const [expanded, setExpanded] = useState(false);
  const full=video.speech?.slices || [];
  const cited = index == null ? undefined : full.find((line) => line.index === index);
  const lines = index == null ? full : cited ? [cited] : [];
  const revisedTranscript = index == null && video.transcript &&
    video.transcript !== full.map((line) => line.text).join("\n");
  const base=researchPath(taskId)+"/speech/"+encodeURIComponent(video.id);
  if (!lines.length) {
    if (index != null) return null;
    if (video.transcript) return <details className="disclosure"><summary>{video.transcriptBy ? "已校对口播原文" : "视频口播原文"}</summary><p className="verbatim">{video.transcript}</p></details>;
    return <p className="hint">{video.speech?.status === "no_speech" ? "原视频未检测到口播。" :
      video.speech?.message || "口播原文待提取。"}</p>;
  }
  return <details className="disclosure speech-slices" onToggle={(event) => {
    setExpanded(event.currentTarget.open);
    if (!event.currentTarget.open) setActive(undefined);
  }}>
    <summary><Film size={14} />{index == null ? "口播与逐句切片 · " + full.length + " 句" : "查看口播切片与截图"}</summary>
    {expanded && revisedTranscript && (
      <div>
        <b>{video.transcriptBy ? "人工校对原文" : "本期口播全文"}</b>
        <p className="verbatim">{video.transcript}</p>
      </div>
    )}
    {expanded && <p className="hint">以下为自动转写及相应时间的画面，可播放原声核对。</p>}
    {expanded && <ol>
      {lines.map((line) => <li className="speech-line" key={line.index} value={line.index}>
        {line.hasFrame && <img loading="lazy" src={base+"/frames/"+line.index} alt={"第 " + line.index + " 句视频截图"} />}
        <div>
          <p>{line.text}</p>
          <small className="hint">{timestamp(line.startMs)} 至 {timestamp(line.endMs)}</small>
          <button type="button" className="speech-play" aria-pressed={active===line.index}
            onClick={() => setActive(active===line.index ? undefined : line.index)}>
            <Play size={14} />{active===line.index ? "收起播放" : "播放本句"}
          </button>
          {active===line.index && <SlicePlayer key={line.index} base={base} line={line} />}
        </div>
      </li>)}
    </ol>}
  </details>;
}
