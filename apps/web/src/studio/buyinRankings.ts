import type { RankedVideo, Research, Video } from "./researchApi";

export type RankingMetric = "gmv" | "settlement";
type Boards = Pick<Research, "analysisBasis" | "buyin" | "settlement" | "points" | "gmvCoverage">;
export const rankingNames = {
  settlement: "结算金额榜",
  gmv: "精确成交 GMV 榜",
};
export function basis(task: Boards): RankingMetric {
  if (task.analysisBasis) return task.analysisBasis;
  const count = task.settlement?.length || 0;
  if (task.buyin?.length === 10 && task.points?.length) return "gmv";
  return count === 10 || count > (task.buyin?.length || 0)
    ? "settlement"
    : "gmv";
}
export function rankingRows(task: Boards, metric = basis(task)): RankedVideo[] {
  return (metric === "settlement" ? task.settlement : task.buyin) ?? [];
}
export function publicWorkUrl(row: Pick<RankedVideo, "url" | "evidenceType" | "linkStatus">): string | undefined {
  if (!row.url || row.linkStatus === "pending") return;
  if (row.evidenceType === "official_report_row") {
    if (row.linkStatus !== "verified" || !/^https:\/\/(?:www\.)?douyin\.com\/video\/\d{1,32}$/.test(row.url)) return;
    return row.url;
  }
  try {
    const url = new URL(row.url);
    if (!/^https?:$/.test(url.protocol) || /(^|\.)jinritemai\.com$/i.test(url.hostname)) return;
    return row.url;
  } catch {
    return;
  }
}
export function rankingLinkProgress(rows: RankedVideo[]) {
  if (!rows.length) return "";
  const label = rows.every(row => row.evidenceType === "official_report_row") ? "官方榜单" : "本榜已收录";
  const links = rows.filter(row => publicWorkUrl(row)).length;
  return label + " " + rows.length + " 条，已核实作品链接 " + links + "/" + rows.length + "。";
}
export function rankingsProgress(task: Boards) {
  return (
    "结算金额榜 " +
    (task.settlement?.length || 0) +
    "/10 条 · 精确成交 GMV 榜 " +
    (task.buyin?.length || 0) +
    "/10 条"
  );
}
export function rankingPeriod(
  row: Pick<Video, "periodStart" | "periodEnd" | "periodLabel" | "observedOn">,
) {
  const period =
    row.periodStart && row.periodEnd
      ? row.periodStart + " 至 " + row.periodEnd
      : row.periodLabel;
  const date = row.observedOn?.match(/^(\d{4})-(\d{2})-(\d{2})(?:$|T)/);
  const read = date
    ? date[1] + "年" + Number(date[2]) + "月" + Number(date[3]) + "日读取"
    : undefined;
  return [period, read].filter(Boolean).join(" · ");
}
export function exactGmvCents(row: Pick<Video, "gmv" | "gmvCents">): bigint | null {
  const cents = row.gmvCents;
  if (typeof cents === "string" && /^\d+$/.test(cents)) return BigInt(cents);
  if (typeof cents === "number" && Number.isSafeInteger(cents) && cents >= 0)
    return BigInt(cents);
  if (typeof row.gmv !== "number" || !Number.isFinite(row.gmv) || row.gmv < 0)
    return null;
  const text = String(row.gmv);
  if (
    !/^\d+(\.\d{1,2})?$/.test(text) ||
    row.gmv * 100 > Number.MAX_SAFE_INTEGER
  )
    return null;
  const [yuan, fraction = ""] = text.split(".");
  return BigInt(yuan) * 100n + BigInt(fraction.padEnd(2, "0"));
}
export function yuanText(cents: bigint) {
  return (
    "¥" +
    (cents / 100n).toLocaleString("zh-CN") +
    "." +
    (cents % 100n).toString().padStart(2, "0")
  );
}
