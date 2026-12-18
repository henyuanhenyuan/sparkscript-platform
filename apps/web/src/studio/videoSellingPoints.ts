import type { Point } from "./researchApi";

export function videoSellingPoints(videoId: string, transcript: string, points: Point[]) {
  const offsets = [0];
  for (const character of transcript) offsets.push(offsets[offsets.length - 1] + character.length);
  const spoken: { label: string; quote: string; quoteStart: number; mentionStart: number }[] = [];
  for (const point of points) {
    let first: { quote: string; quoteStart: number; mentionStart: number } | undefined;
    for (const evidence of point.evidence ?? []) {
      if (evidence.videoId !== videoId || evidence.field !== "transcript" || !evidence.quote) continue;
      const start = evidence.quoteStart == null ? transcript.indexOf(evidence.quote) : offsets[evidence.quoteStart];
      if (start == null || start < 0 || !transcript.startsWith(evidence.quote, start)) continue;
      const mention = evidence.mentionStart == null ? start : offsets[evidence.mentionStart];
      const position = mention != null && mention >= start && mention < start + evidence.quote.length ? mention : start;
      if (!first || position < first.mentionStart) first = { quote: evidence.quote, quoteStart: start, mentionStart: position };
    }
    if (first) spoken.push({ label: point.label, ...first });
  }
  return spoken.sort((left, right) => left.mentionStart - right.mentionStart);
}
