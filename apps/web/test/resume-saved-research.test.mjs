import { test } from "node:test";
import assert from "node:assert/strict";
import { resumeSavedResearch } from "../src/studio/resumeSavedResearch.ts";

test("returned continuation attaches to its SSE without posting another run, even if already finished", async () => {
  const task = { id: "same-task", revision: 12 };
  for (const status of ["queued", "running", "completed"]) {
    const run = {
      id: "scheduled",
      taskId: task.id,
      action: "continue",
      status,
    };
    const subscriptions = [];
    await resumeSavedResearch(
      task,
      run,
      (r) => subscriptions.push(r),
      () => assert.fail("unexpected POST /runs"),
    );
    assert.deepEqual(subscriptions, [run]);
  }
});

test("a legacy mutation response starts one continuation using the persisted revision", async () => {
  const task = { id: "same-task", revision: 13 };
  const calls = [];
  await resumeSavedResearch(
    task,
    undefined,
    () => assert.fail("no run to attach"),
    async (t, action) => calls.push([t, action]),
  );
  assert.deepEqual(calls, [[task, "continue"]]);
});
