import test from "node:test";
import assert from "node:assert/strict";
import { generationState } from "../src/studio/generationState.ts";
import { hasBenchmarkTemplate } from "../src/studio/scriptDraft.ts";
import { draftFrom, draftChanges } from "../src/studio/scriptDraft.ts";
const base = {
  reviewed: true,
  acceptedIds: ["a", "b"],
  buyin: [{ id: "g1", transcript: "细腻。贴合。透亮。" }],
  points: ["细腻", "贴合", "透亮"].map((label) => ({
    label,
    evidence: [{ videoId: "g1", field: "transcript", quote: label + "。" }],
  })),
  benchmarks: [
    { id: "a", openingText: "开头", closingText: "结尾" },
    { id: "b", suggestedOpening: "建议", suggestedClosing: "建议" },
  ],
};
const standardTask = {
  ...base,
  scriptFormat: "standard",
  benchmarks: base.acceptedIds.map((id) => ({
    id,
    standardScriptId: "blush-countdown",
    openingText: "开场",
    closingText: "收尾",
  })),
};
test("a saved generation selection controls the queue and rejected benchmarks stay unavailable", () => {
  const narrowed = { ...standardTask, generationBenchmarkIds: ["b"] };
  const state = generationState(narrowed);
  assert.deepEqual(state.available.map((video) => video.id), ["a", "b"]);
  assert.deepEqual(state.selectedIds, ["b"]);
  assert.deepEqual(state.remaining, ["b"]);
  const blank = generationState({ ...narrowed, generationBenchmarkIds: [] });
  assert.deepEqual(blank.remaining, []);
  assert.equal(blank.ready, false);
  const rejected = generationState({ ...narrowed, rejectedBenchmarks: [{ videoId: "b" }] });
  assert.deepEqual(rejected.available.map((video) => video.id), ["a"]);
  assert.deepEqual(rejected.selectedIds, []);
});
test("candidate readiness requires three attributable product points", () => {
  assert.equal(generationState(standardTask).ready, true);
  assert.deepEqual(generationState(standardTask).nextAction, { kind: "generate" });
  const fewer = generationState({ ...standardTask, points: standardTask.points.slice(0, 2) });
  assert.equal(fewer.ready, false);
  assert.deepEqual(fewer.nextAction, { kind: "analysis" });
  const unsourced = generationState({
    ...standardTask,
    points: [...standardTask.points.slice(0, 2), { label: "第三个待溯源卖点", evidence: [] }],
  });
  assert.equal(unsourced.ready, false);
  assert.deepEqual(unsourced.nextAction, { kind: "analysis" });
  const extraThirdPoint = generationState({
    ...standardTask,
    points: [...standardTask.points, { label: "第四个卖点", evidence: [] }],
  });
  assert.equal(extraThirdPoint.ready, true);
  const missing = generationState({ ...standardTask, acceptedIds: ["missing"] });
  assert.equal(missing.ready, false);
  assert.deepEqual(missing.nextAction, { kind: "benchmarks" });
  const unverifiedCart = generationState({
    ...standardTask,
    benchmarks: standardTask.benchmarks.map((b) => ({ ...b, cartSelectionStatus: "missing" })),
  });
  assert.equal(unverifiedCart.ready, false);
  assert.deepEqual(unverifiedCart.nextAction, { kind: "benchmarks" });
  const verifiedCartNote = generationState({
    ...standardTask,
    benchmarks: standardTask.benchmarks.map((b) => ({
      ...b,
      cartSelectionStatus: "missing",
      benchmarkCheck: { by: "审核员", at: "now", note: "已查看原视频挂车，同品类符合要求" },
    })),
  });
  assert.equal(verifiedCartNote.ready, true);
  assert.deepEqual(verifiedCartNote.nextAction, { kind: "generate" });
  const selfRef = generationState({
    ...standardTask,
    benchmarks: standardTask.benchmarks.map((b) => ({
      ...b,
      selfReference: true,
      cartSelectionStatus: "self",
    })),
  });
  assert.equal(selfRef.ready, true);
  assert.deepEqual(selfRef.nextAction, { kind: "generate" });
});
test("standard rows retain their order and source in the editor and only editable fields are submitted", () => {
  const parts = [
    { id: "standard-line-1", mode: "画面", speech: "", visual: "包装近景" },
    { id: "standard-line-2", mode: "口播", speech: "原开头", visual: "" },
    { id: "standard-line-3", mode: "口播", speech: "关于商品", visual: "" },
    { id: "standard-line-4", mode: "口播", speech: "原结尾", visual: "" },
  ].map((s, i) => ({
    ...s,
    label: "行" + i,
    sourceLine: i + 1,
    standardScriptId: "blush-countdown",
    referenceImages: [],
  }));
  const script = {
    segments: parts,
    lockedSegmentIds: ["standard-line-2", "standard-line-4"],
  };
  assert.equal(hasBenchmarkTemplate(script), true);
  const source = draftFrom(script);
  const edited = {
    ...source,
    segments: source.segments.map((p, i) =>
      i === 2 ? { ...p, speech: "修订的商品句" } : p,
    ),
  };
  assert.deepEqual(draftChanges(edited, source).segments[2], {
    id: "standard-line-3",
    speech: "修订的商品句",
  });
});
test("candidate mode generates full scripts without opening or closing quotes", () => {
  const state = generationState(base);
  assert.equal(state.ready, true);
  assert.deepEqual(state.nextAction, { kind: "generate" });
  assert.equal(state.candidateCount, 3);
  const batch = {
    id: "b1",
    createdAt: "now",
    benchmarkIds: ["a"],
    candidateCount: 2,
    candidates: [{ id: "c1", index: 1, title: "候选 1", segments: [], createdAt: "now", status: "ready" }],
  };
  const withBatch = generationState({ ...base, scriptCandidateBatch: batch, scriptCandidateCount: 2 });
  assert.equal(withBatch.candidates.length, 1);
  assert.equal(withBatch.candidateCount, 2);
  const adopted = generationState({ ...base, scriptId: "s1", scriptAdoptedAt: "now" });
  assert.equal(adopted.adopted, true);
  assert.deepEqual(adopted.remaining, []);
});
test("script readiness uses the pinned analysis originals from the task", () => {
  const task = {
    ...base,
    analysisBasis: "settlement",
    analysisVideos: base.buyin,
    buyin: [],
  };
  const withSuggestions = generationState(task);
  assert.equal(withSuggestions.sourcedPoints, 3);
  assert.deepEqual(withSuggestions.nextAction, { kind: "generate" });
  assert.equal(generationState({ ...task, buyin: base.buyin, analysisVideos: [] }).sourcedPoints, 0);
});
test("manual scripts remain structurally editable unless their template and boundary locks match", () => {
  const segments = ["opening", "point-1", "point-2", "point-3", "closing"].map(
    (id) => ({ id }),
  );
  assert.equal(
    hasBenchmarkTemplate({
      segments,
      lockedSegmentIds: ["opening", "closing"],
    }),
    true,
  );
  assert.equal(
    hasBenchmarkTemplate({
      segments,
      sentenceLocks: [
        { segmentId: "opening", benchmarkQuote: true },
        { segmentId: "closing", benchmarkQuote: true },
      ],
    }),
    true,
  );
  assert.equal(
    hasBenchmarkTemplate({ segments, lockedSegmentIds: ["opening"] }),
    false,
  );
  assert.equal(
    hasBenchmarkTemplate({
      segments: [{ id: "m1" }],
      lockedSegmentIds: ["m1"],
    }),
    false,
  );
});
