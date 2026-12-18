import { formats } from "./researchApi";

export default function FormatChart({ counts }: { counts: Record<string, number> }) {
  const rows = formats.map((format) => ({ format, count: counts[format] || 0 }));
  const maximum = Math.max(1, ...rows.map(({ count }) => count));
  return (
    <div className="format-chart format-bars" role="img"
      aria-label={rows.map(({ format, count }) => `${format} ${count} 条`).join("，")}>
      {rows.map(({ format, count }) => (
        <div key={format} className="format-row">
          <span>{format}</span>
          <div className="format-track">
            <div className="format-bar" style={{ width: `${count / maximum * 100}%` }}>
              <span>{count}</span>
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}
