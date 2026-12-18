import test from "node:test";
import assert from "node:assert/strict";
import {
  viewStage,
  stageViewState,
  frontier,
  nextAfterSuccess,
  requirements,
  stageHref,
} from "../src/studio/stageAccess.ts";

const empty = {
  step: "discovery",
  discovery: { total: 0, ready: false },
  buyin: [],
  category: "茶饮",
  points: [],
  acceptedIds: [],
  reviewed: false,
};
const leads = {
  ...empty,
  sourceReports: {
    discovery: { leads: [{ url: "https://example.test/video" }] },
  },
};
const ranked = {
  ...leads,
  buyin: Array.from({ length: 10 }, (_, id) => ({ id })),
};
const analyzed = { ...ranked, points: [{ label: "保温" }] };
const reviewed = { ...analyzed, acceptedIds: ["v"], reviewed: true };

test("无任何真实结果的失败报告不会解锁百应，已成功返回的空搜索可以继续", () => {
  const dry = {
    sourceUrl: "https://example.test/search",
    collectedAt: "2026-12-02",
  };
  const report = (r) =>
    frontier(requirements({ ...empty, sourceReports: { discovery: r } }));
  assert.equal(
    report({ ...dry, warnings: ["连接失败"], searchSucceeded: false }),
    "discovery",
  );
  assert.equal(
    report({ ...dry, warnings: [], searchSucceeded: true }),
    "buyin",
  );
});

test("阶段前置依次解锁，零入样有线索可进入百应，人工采用后可进末页核对首尾", () => {
  const tasks = [empty, leads, ranked, analyzed, reviewed];
  const stages = ["discovery", "buyin", "analysis", "benchmarks", "script"];
  assert.deepEqual(
    tasks.map((t) => frontier(requirements(t))),
    stages,
  );
  for (let i = 0; i < tasks.length - 1; i++)
    assert.equal(
      nextAfterSuccess(tasks[i], tasks[i + 1], stages[i]),
      stages[i + 1],
    );
  assert.equal(
    frontier(requirements({ ...leads, buyin: [{ id: 1 }] })),
    "buyin",
  );
  assert.equal(
    frontier(requirements({ ...analyzed, category: "" })),
    "analysis",
  );
});
test("五个阶段的深链均可查看，未知路径回到当前业务环节", () => {
  for (const stage of [
    "discovery",
    "buyin",
    "analysis",
    "benchmarks",
    "script",
  ])
    assert.equal(viewStage(stage, "buyin"), stage);
  assert.equal(viewStage(null, "analysis"), "analysis");
  assert.equal(viewStage("unknown", "analysis"), "analysis");
  assert.equal(
    stageHref("a/b", "buyin", new URLSearchParams("sort=gmv&stage=script")),
    "/research/a%2Fb?sort=gmv&stage=buyin",
  );
});
test("待办前后使用不同查看状态，即使历史任务后续阶段已有结果也不可越过执行前置", () => {
  const access = requirements(leads);
  assert.equal(stageViewState("discovery", "buyin", access, false), "complete");
  assert.equal(stageViewState("buyin", "buyin", access, false), "current");
  for (const stage of ["analysis", "benchmarks", "script"])
    assert.equal(stageViewState(stage, "buyin", access, false), "preview");
  assert.equal(
    stageViewState(
      "script",
      "buyin",
      { ...access, script: { ready: true } },
      false,
    ),
    "preview",
  );
  assert.equal(
    stageViewState("script", "script", requirements(reviewed), true),
    "complete",
  );
});
test("服务端对不齐的历史数据优先，推进只发生在原先的当前环节", () => {
  assert.equal(
    frontier(requirements({ ...empty, step: "complete" })),
    "script",
  );
  assert.equal(
    frontier(
      requirements({
        ...reviewed,
        step: "complete",
        stageAccess: {
          analysis: {
            ready: false,
            reason: "排名待补全",
            nextRequired: "buyin",
          },
        },
      }),
    ),
    "buyin",
  );
  assert.equal(nextAfterSuccess(leads, ranked, "discovery"), null);
  assert.equal(nextAfterSuccess(leads, leads, "buyin"), null);
  assert.equal(nextAfterSuccess(empty, reviewed, "discovery"), "buyin");
});
