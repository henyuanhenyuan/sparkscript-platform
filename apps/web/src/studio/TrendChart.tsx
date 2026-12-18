import { useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import type { TrendRow } from "./Dashboard";

const margin = { left: 34, right: 20, top: 14, bottom: 28 };
const series = [
  { key: "tasks", color: "#16745e" },
  { key: "scripts", color: "#8a6933" },
] as const;

function dayPosition(index: number, length: number) {
  return length <= 1 ? 0.5 : index / (length - 1);
}

function drawTrend(
  context: CanvasRenderingContext2D, width: number, height: number,
  rows: TrendRow[], maximum: number, step: number,
) {
  const plotWidth = Math.max(0, width - margin.left - margin.right);
  const bottom = height - margin.bottom;
  const lastX = margin.left + plotWidth;
  const x = (index: number) => margin.left + plotWidth * dayPosition(index, rows.length);
  const y = (value: number) => bottom - (bottom - margin.top) * value / maximum;

  context.clearRect(0, 0, width, height);
  context.font = "12px sans-serif";
  context.fillStyle = "#52695d";
  context.textAlign = "right";
  context.textBaseline = "middle";
  context.lineWidth = 1;
  for (let value = 0; value <= maximum; value += step) {
    const at = y(value);
    context.setLineDash(value ? [3, 2] : []);
    context.strokeStyle = value ? "rgba(76,107,80,.16)" : "#bdcbbf";
    context.beginPath();
    context.moveTo(margin.left, at);
    context.lineTo(lastX, at);
    context.stroke();
    context.fillText(String(value), margin.left - 8, at, margin.left - 8);
  }

  context.textAlign = "center";
  const dateEvery = Math.max(1, Math.ceil(rows.length / 5));
  let previousDateX = -Infinity;
  for (let index = 0; index < rows.length; index += dateEvery) {
    const at = x(index);
    const label = rows[index].date.slice(5);
    if (at - previousDateX < context.measureText(label).width + 6) continue;
    context.fillText(label, at, bottom + 13);
    previousDateX = at;
  }

  for (const { key, color } of series) {
    const line = new Path2D();
    rows.forEach((row, index) => {
      if (index === 0) line.moveTo(x(index), y(row[key]));
      else line.lineTo(x(index), y(row[key]));
    });
    if (key === "tasks" && rows.length > 1) {
      const area = new Path2D(line);
      area.lineTo(x(rows.length - 1), bottom);
      area.lineTo(x(0), bottom);
      area.closePath();
      context.fillStyle = "rgba(61,145,104,.14)";
      context.fill(area);
    }
    context.strokeStyle = color;
    context.lineWidth = key === "tasks" ? 3 : 2;
    context.setLineDash(key === "tasks" ? [] : [5, 4]);
    context.stroke(line);
    if (rows.length > 10) continue;
    context.fillStyle = color;
    rows.forEach((row, index) => {
      const left = x(index), top = y(row[key]);
      if (key === "tasks") {
        context.beginPath();
        context.arc(left, top, 2.5, 0, 2 * Math.PI);
        context.fill();
      } else {
        context.fillRect(left - 2.5, top - 2.5, 5, 5);
      }
    });
  }
}

export default function TrendChart({ rows }: { rows: TrendRow[] }) {
  const element = useRef<HTMLCanvasElement>(null);
  const size = useRef({ width: 0, height: 0 });
  const [hover, setHover] = useState<number | null>(null);
  const { maximum, step } = useMemo(() => {
    const peak = rows.reduce((largest, row) => Math.max(largest, row.tasks, row.scripts), 2);
    const step = Math.ceil(peak / 5);
    return { maximum: Math.ceil(peak / step) * step, step };
  }, [rows]);

  useEffect(() => {
    const canvas = element.current;
    if (!canvas) return;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("无法绘制趋势图。");
    const observer = new ResizeObserver(() => {
      const width = canvas.clientWidth, height = canvas.clientHeight;
      if (!width || !height) return;
      size.current = { width, height };
      const scale = window.devicePixelRatio || 1;
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
      context.setTransform(canvas.width / width, 0, 0, canvas.height / height, 0, 0);
      drawTrend(context, width, height, rows, maximum, step);
    });
    observer.observe(canvas);
    return () => observer.disconnect();
  }, [rows, maximum, step]);

  function inspectDay(event: PointerEvent<HTMLDivElement>) {
    const { offsetX, offsetY } = event.nativeEvent;
    const { width, height } = size.current;
    const plotWidth = width - margin.left - margin.right;
    const x = offsetX - margin.left;
    if (!rows.length || plotWidth <= 0 || x < 0 || x > plotWidth ||
        offsetY < margin.top || offsetY > height - margin.bottom) {
      setHover(null);
      return;
    }
    setHover(Math.round(x * (rows.length - 1) / plotWidth));
  }

  const row = hover === null ? undefined : rows[hover];
  const position = dayPosition(hover ?? 0, rows.length);
  return (
    <div className="trend-chart trend-surface" role="img"
      aria-label="新建研究与入库脚本每日数量，可展开下方数据表。"
      onPointerMove={inspectDay} onPointerDown={inspectDay}
      onPointerLeave={() => setHover(null)} onPointerCancel={() => setHover(null)}>
      <canvas ref={element} aria-hidden="true" />
      {row && (
        <div className="trend-crosshair" aria-hidden="true" style={{
          top: margin.top, bottom: margin.bottom,
          left: `calc(${margin.left}px + (100% - ${margin.left + margin.right}px) * ${position})`,
        }}>
          {series.map(({ key, color }) => (
            <i key={key} style={{ bottom: `${row[key] / maximum * 100}%`, backgroundColor: color }} />
          ))}
          <div className="trend-tooltip" style={{ [position > 0.5 ? "right" : "left"]: 9 }}>
            {row.date.slice(5)}
            <span><i style={{ backgroundColor: series[0].color }} />新建研究<b>{row.tasks}</b></span>
            <span><i style={{ backgroundColor: series[1].color }} />入库脚本<b>{row.scripts}</b></span>
          </div>
        </div>
      )}
    </div>
  );
}
