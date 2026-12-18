import type { Research, Video } from "./researchApi";

export function sampleBalance(
  discovery: Research["discovery"],
  sampleSize: number,
) {
  const highTarget = discovery.highTarget ?? Math.ceil(sampleSize / 2);
  const ordinaryTarget = discovery.ordinaryTarget ?? Math.floor(sampleSize / 2);
  let rows = discovery.sample;
  let high = 0,
    ordinary = 0;
  if (typeof discovery.balancedReady === "boolean") {
    high =
      discovery.sampleHighLikes ??
      rows.filter((v) => typeof v.likes === "number" && v.likes >= 5000).length;
    ordinary = rows.length - high;
  } else {
    // Earlier snapshots contained recent videos without equal group quotas.
    const selected: Video[] = [];
    for (const video of rows) {
      if (typeof video.likes !== "number") continue;
      if (video.likes >= 5000) {
        if (high >= highTarget) continue;
        high++;
      } else {
        if (ordinary >= ordinaryTarget) continue;
        ordinary++;
      }
      selected.push(video);
    }
    rows = selected;
  }
  const missingHigh = discovery.missingHigh ?? Math.max(0, highTarget - high);
  const missingOrdinary =
    discovery.missingOrdinary ?? Math.max(0, ordinaryTarget - ordinary);
  return {
    rows,
    high,
    ordinary,
    highTarget,
    ordinaryTarget,
    missingHigh,
    missingOrdinary,
    ready:
      discovery.balancedReady ?? (missingHigh === 0 && missingOrdinary === 0),
  };
}
