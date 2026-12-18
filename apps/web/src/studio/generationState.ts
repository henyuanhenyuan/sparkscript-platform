import type { Research, ScriptCandidateBatch, Video } from "./researchApi";
import { rankingRows } from "./buyinRankings.ts";

export const DEFAULT_CANDIDATE_COUNT = 3;
export const MIN_CANDIDATE_COUNT = 1;
export const MAX_CANDIDATE_COUNT = 5;

export function candidateCount(task: Pick<Research, "scriptCandidateCount">) {
  const value = task.scriptCandidateCount ?? DEFAULT_CANDIDATE_COUNT;
  return Math.max(MIN_CANDIDATE_COUNT, Math.min(MAX_CANDIDATE_COUNT, Math.trunc(value)));
}

type NextGenerationAction = { kind: "benchmarks" | "analysis" | "generate" };

function sourcedPointCount(task: Research) {
  const originals = task.analysisVideos ?? rankingRows(task);
  const sources = new Map(originals.map((video) => [video.id, video]));
  return task.points.slice(0, 3).filter(
    (point) =>
      point.label?.trim() &&
      point.evidence?.some((e) => {
        const source = sources.get(e.videoId);
        if (!source || !e.quote?.trim()) return false;
        if (e.field === "transcript") return source.transcript?.includes(e.quote);
        return false;
      }),
  ).length;
}

export function generationState(task: Research) {
  const byId = new Map(task.benchmarks.map((v) => [v.id, v]));
  const rejected = new Set(task.rejectedBenchmarks?.map((entry) => entry.videoId));
  const accepted = task.acceptedIds.filter((id) => !rejected.has(id));
  const available = accepted.map((id) => byId.get(id)).filter((v): v is Video => Boolean(v));
  const explicitlySelected = task.generationBenchmarkIds;
  const selectedIds = accepted.filter((id) => explicitlySelected == null || explicitlySelected.includes(id));
  const videos = available.filter((video) => selectedIds.includes(video.id));
  const batch: ScriptCandidateBatch | undefined = task.scriptCandidateBatch;
  const candidates = batch?.candidates ?? [];
  const adopted = Boolean(task.scriptId);
  const sourcedPoints = sourcedPointCount(task);
  const remaining = adopted ? [] : selectedIds;
  let nextAction: NextGenerationAction | null = null;
  if (remaining.length) {
    if (!task.reviewed || remaining.some((id) => {
      const video = byId.get(id);
      const cartMissingOrWrong =
        video?.cartSelectionStatus === "missing" || video?.cartSelectionStatus === "different";
      const manuallyVerified = Boolean(video?.benchmarkCheck?.note?.trim());
      return !video || (!video.selfReference && !manuallyVerified && cartMissingOrWrong);
    })) {
      nextAction = { kind: "benchmarks" };
    } else if (sourcedPoints < 3) {
      nextAction = { kind: "analysis" };
    } else {
      nextAction = { kind: "generate" };
    }
  }
  return {
    available,
    selectedIds,
    videos,
    adopted,
    candidates,
    batch,
    candidateCount: candidateCount(task),
    remaining,
    sourcedPoints,
    nextAction,
    ready: nextAction?.kind === "generate",
  };
}
