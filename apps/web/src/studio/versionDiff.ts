import type { ScriptRecord, Segment, Version } from "../core/types";

type Saved = Pick<Version, "number" | "segments"> & Partial<Pick<Version, "authorName" | "createdAt" | "summary">>;
type TextField = "speech" | "visual";
export type SegmentChange = {
  id: string;
  label: string;
  kind: "added" | "removed" | "changed";
  fields: { field: TextField; before?: string; after?: string }[];
};

export function savedVersions(versions: Version[], current: ScriptRecord): Saved[] {
  const byNumber = new Map<number, Saved>();
  for (const version of versions) {
    if (Number.isInteger(version.number) && version.number > 0 && version.number <= current.version) {
      byNumber.set(version.number, version);
    }
  }
  // The current document is a saved revision too. Older revisions must have their own snapshot.
  const currentEntry = byNumber.get(current.version);
  byNumber.set(current.version, { ...currentEntry, number: current.version, segments: current.segments,
    createdAt: currentEntry?.createdAt ?? current.updatedAt });
  return [...byNumber.values()].sort((a, b) => b.number - a.number);
}

function indexSegments(segments: Segment[]) {
  if (!Array.isArray(segments) || !segments.length) return null;
  const indexed = new Map<string, Segment>();
  for (const part of segments) {
    if (!part || typeof part.id !== "string" || !part.id.trim() || indexed.has(part.id) ||
        typeof part.speech !== "string" || typeof part.visual !== "string") return null;
    indexed.set(part.id, part);
  }
  return indexed;
}

export function compareVersions(before: Saved, after: Saved): SegmentChange[] | null {
  if (after.number !== before.number + 1) return null;
  const previous = indexSegments(before.segments);
  const next = indexSegments(after.segments);
  if (!previous || !next) return null;
  const changes: SegmentChange[] = [];
  for (const id of new Set([...next.keys(), ...previous.keys()])) {
    const left = previous.get(id);
    const right = next.get(id);
    const fields = (["speech", "visual"] as const)
      .filter(field => left?.[field] !== right?.[field])
      .map(field => ({ field, before: left?.[field], after: right?.[field] }));
    if (fields.length) changes.push({
      id, label: right?.label || left?.label || id, fields,
      kind: !left ? "added" : !right ? "removed" : "changed",
    });
  }
  return changes;
}
