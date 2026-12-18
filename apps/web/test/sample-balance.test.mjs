import test from "node:test";
import assert from "node:assert/strict";
import { sampleBalance } from "../src/studio/sampleBalance.ts";

test("legacy samples count exactly 5000 as high and cap each group independently", () => {
  const sample = [4999, 4998, 4997, 5000, 7000].map((likes, id) => ({
    id,
    likes,
  }));
  const result = sampleBalance({ sample, sampleHighLikes: 1, ready: true }, 4);
  assert.deepEqual(
    result.rows.map((v) => v.likes),
    [4999, 4998, 5000, 7000],
  );
  assert.equal(result.high, 2);
  assert.equal(result.ordinary, 2);
  assert.equal(result.ready, true);
});
test("an empty ordinary quota stays unfilled with surplus high videos", () => {
  const sample = [{ likes: 5000 }, { likes: 9000 }, { likes: 5100 }];
  const q = sampleBalance({ sample }, 4);
  assert.deepEqual(
    [q.high, q.ordinary, q.missingHigh, q.missingOrdinary, q.ready],
    [2, 0, 0, 2, false],
  );
});
test("current summaries report progress even when collection is complete", () => {
  const q = sampleBalance(
    {
      sample: [{ likes: 5000 }, { likes: 1000 }, { likes: 1001 }],
      highTarget: 2,
      ordinaryTarget: 2,
      sampleHighLikes: 1,
      missingHigh: 1,
      missingOrdinary: 0,
      ready: true,
      balancedReady: false,
    },
    4,
  );
  assert.deepEqual(
    [q.high, q.ordinary, q.missingHigh, q.missingOrdinary, q.ready],
    [1, 2, 1, 0, false],
  );
});
test("an odd historical sample allocates the extra slot to the high group", () => {
  const q = sampleBalance({ sample: [] }, 5);
  assert.deepEqual(
    [q.highTarget, q.ordinaryTarget, q.missingHigh, q.missingOrdinary],
    [3, 2, 3, 2],
  );
});
