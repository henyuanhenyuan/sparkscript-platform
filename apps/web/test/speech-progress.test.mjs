import { test } from "node:test";
import assert from "node:assert/strict";
import { speechProgress } from "../src/studio/speechProgress.ts";

test("ten attempted speech checks cannot report ten extracted transcripts", () => {
  assert.equal(speechProgress({ completed: 10, total: 10, succeeded: 0, failed: 10 }),
    "口播检查完成 10/10 · 成功 0 条 · 失败 10 条");
  assert.equal(speechProgress({ completed: 10, total: 10 }), "口播检查完成 10/10");
  assert.equal(speechProgress({ completed: 2, total: 3, succeeded: 1, failed: 0, silent: 1 }),
    "口播检查完成 2/3 · 成功 1 条 · 无口播 1 条");
});
