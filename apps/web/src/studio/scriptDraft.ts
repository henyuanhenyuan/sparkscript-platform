import type { ScriptRecord } from "../core/types";

type ScriptText = Pick<ScriptRecord, "title" | "product" | "creator">;
export type SegmentInput = {
  id?: string;
  label: string;
  mode: string;
  speech: string;
  visual: string;
};
type SegmentEdit = Partial<SegmentInput>;
export type DraftSegment = SegmentInput & { key: number };
export type ScriptDraft = ScriptText & { segments: DraftSegment[] };
type Source = ScriptText & { segments: SegmentInput[] };

const templateIds = ["opening", "point-1", "point-2", "point-3", "closing"];
export function hasBenchmarkTemplate(
  script?: Pick<
    ScriptRecord,
    "segments" | "sentenceLocks" | "lockedSegmentIds"
  >,
) {
  if (script?.segments[0]?.standardScriptId) return true;
  if (
    !script ||
    script.segments.length !== templateIds.length ||
    !script.segments.every((s, i) => s.id === templateIds[i])
  )
    return false;
  const boundaries =
    script.lockedSegmentIds ??
    script.sentenceLocks
      ?.filter((l) => l.benchmarkQuote)
      .map((l) => l.segmentId) ??
    [];
  return boundaries.includes("opening") && boundaries.includes("closing");
}

export function newSegment(key: number): DraftSegment {
  return {
    key,
    label: key === 0 ? "开头" : "新段落",
    mode: "口播",
    speech: "",
    visual: "",
  };
}

export function draftFrom(source?: Source): ScriptDraft {
  return {
    title: source?.title || "",
    product: source?.product || "",
    creator: source?.creator || "",
    segments: source
      ? source.segments.map((s, key) => ({
          key,
          id: s.id,
          label: s.label ?? "",
          mode: s.mode ?? "",
          speech: s.speech ?? "",
          visual: s.visual ?? "",
        }))
      : [newSegment(0)],
  };
}

function segmentBody(segment: DraftSegment): SegmentInput {
  const { key, ...body } = segment;
  return body;
}

export function draftChanges(draft: ScriptDraft, initial?: ScriptDraft) {
  const changes: Partial<ScriptText & { segments: SegmentEdit[] }> = {};
  for (const field of ["title", "product", "creator"] as const) {
    if (!initial || draft[field] !== initial[field])
      changes[field] = draft[field];
  }
  const segments = draft.segments.map(segmentBody);
  if (
    !initial ||
    JSON.stringify(segments) !==
      JSON.stringify(initial.segments.map(segmentBody))
  ) {
    const original = new Map(initial?.segments.map((p) => [p.id, p]));
    changes.segments = segments.map((segment) => {
      const prior = segment.id && original.get(segment.id);
      if (!prior) return segment;
      const edit: SegmentEdit = { id: segment.id };
      for (const field of ["label", "speech", "visual", "mode"] as const)
        if (segment[field] !== prior[field]) edit[field] = segment[field];
      return edit;
    });
  }
  return changes;
}

export function moveSegment(parts: DraftSegment[], from: number, to: number) {
  if (
    from === to ||
    to < 0 ||
    from < 0 ||
    from >= parts.length ||
    to >= parts.length
  )
    return parts;
  const reordered = parts.slice();
  reordered.splice(to, 0, reordered.splice(from, 1)[0]);
  return reordered;
}
