import { standardFrameUrl } from "./researchApi";
import "./standardScripts.css";

export function StandardFrames({
  id,
  files,
  paragraph,
}: {
  id: string;
  files: string[];
  paragraph?: number;
}) {
  if (!files.length) return null;
  return (
    <div className="standard-frames">
      {files.map((file, index) => (
        <a
          key={index}
          href={standardFrameUrl(id, file)}
          target="_blank"
          rel="noopener noreferrer"
        >
          <img
            src={standardFrameUrl(id, file)}
            loading="lazy"
            alt={`标准稿第 ${paragraph ?? "—"} 段参考图 ${index + 1}`}
          />
        </a>
      ))}
    </div>
  );
}
