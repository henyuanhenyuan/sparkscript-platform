import { test } from "node:test";
import assert from "node:assert/strict";
import { basis, rankingRows } from "../src/studio/buyinRankings.ts";
import { requirements } from "../src/studio/stageAccess.ts";
import { videoSellingPoints } from "../src/studio/videoSellingPoints.ts";

test("ten settlement rows unlock analysis when the GMV board is empty", () => {
  const task = { step: "buyin", discovery: { total: 1 }, buyin: [],
    settlement: Array.from({ length: 10 }, (_, i) => ({ id: "s" + i })),
    points: [], category: "腮红", acceptedIds: [], benchmarks: [], reviewed: false };
  assert.equal(requirements(task).analysis.ready, true);
  assert.equal(basis(task), "settlement");
  assert.equal(rankingRows(task)[0].id, "s0");
  task.buyin = Array.from({ length: 10 }, (_, i) => ({ id: "g" + i }));
  assert.equal(requirements(task).analysis.ready, true);
  assert.equal(rankingRows(task)[0].id, "s0");
});

test("per-video selling points follow original speech order and keep quotes verbatim", () => {
  const transcript = "先讲持久。\n再讲自然显色。持久很好。";
  const points = [
    { label: "自然显色", evidence: [{ videoId: "v1", field: "transcript", quote: "再讲自然显色。", quoteStart: 6 }] },
    { label: "持久", evidence: [{ videoId: "v1", field: "transcript", quote: "持久很好。", quoteStart: 13 },
      { videoId: "v1", field: "transcript", quote: "先讲持久。", quoteStart: 0 }] },
    { label: "其他视频卖点", evidence: [{ videoId: "v2", field: "transcript", quote: "先讲持久。" }] },
  ];
  const original = structuredClone(points);
  assert.deepEqual(videoSellingPoints("v1", transcript, points).map(p => [p.label, p.quote]),
    [["持久", "先讲持久。"], ["自然显色", "再讲自然显色。"]]);
  assert.deepEqual(points, original);
  assert.deepEqual(videoSellingPoints("v1", "", points), []);
});

test("Python code-point quote offsets work after emoji and retain mention order within one sentence", () => {
  const transcript = "😄。\n持久。\n自然显色。";
  const points = [
    { label: "自然显色", evidence: [{ videoId: "v1", field: "transcript", quote: "自然显色。", quoteStart: 7 }] },
    { label: "持久", evidence: [{ videoId: "v1", field: "transcript", quote: "持久。", quoteStart: 3 }] },
  ];
  assert.deepEqual(videoSellingPoints("v1", transcript, points).map(p => p.label), ["持久", "自然显色"]);
  const sentence = "先讲持久，再讲自然显色。";
  points[0].evidence[0] = { videoId: "v1", field: "transcript", quote: sentence, quoteStart: 0, mentionStart: 7 };
  points[1].evidence[0] = { videoId: "v1", field: "transcript", quote: sentence, quoteStart: 0, mentionStart: 2 };
  assert.deepEqual(videoSellingPoints("v1", sentence, points).map(p => p.label), ["持久", "自然显色"]);
});
