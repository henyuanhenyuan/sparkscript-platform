import assert from "node:assert/strict";
import test from "node:test";
import {
  draftChanges,
  draftFrom,
  moveSegment,
  newSegment,
} from "../src/studio/scriptDraft.ts";

const record = {
  title: "旧脚本",
  product: "商品",
  creator: "",
  segments: [
    {
      id: "part-a",
      label: "开头",
      mode: "口播",
      speech: "原始文案",
      visual: "原始画面",
      evidence: ["v1"],
    },
    { id: "part-b", label: "结尾", speech: "", visual: "产品图" },
  ],
};
test("metadata-only edits omit all segment and evidence fields", () => {
  const base = draftFrom(record);
  assert.deepEqual(draftChanges(base, base), {});
  assert.deepEqual(draftChanges({ ...base, title: "新标题" }, base), {
    title: "新标题",
  });
  assert.equal(record.segments[0].evidence[0], "v1");
});
test("editing, reordering and adding use authoritative existing ids and omit temporary keys", () => {
  const base = draftFrom(record);
  const reordered = moveSegment(base.segments, 1, 0);
  const changed = {
    ...base,
    segments: [
      ...reordered.map((p) =>
        p.id === "part-a" ? { ...p, speech: "新文案" } : p,
      ),
      { ...newSegment(2), visual: "结束画面" },
    ],
  };
  const { segments } = draftChanges(changed, base);
  assert.deepEqual(
    segments.map((p) => p.id),
    ["part-b", "part-a", undefined],
  );
  assert.equal(segments[1].speech, "新文案");
  assert.deepEqual(segments[0], { id: "part-b" });
  assert.deepEqual(segments[1], {
    id: "part-a",
    speech: "新文案",
  });
  assert.ok(segments.every((p) => !("key" in p)));
  assert.deepEqual(
    base.segments.map((p) => p.id),
    ["part-a", "part-b"],
  );
});
test("a new script can contain a visual-only segment and no id", () => {
  const base = draftFrom();
  const body = draftChanges({
    ...base,
    title: "视觉稿",
    product: "杯子",
    segments: [{ ...base.segments[0], visual: "杯口特写" }],
  });
  assert.equal(body.segments[0].speech, "");
  assert.equal(body.segments[0].visual, "杯口特写");
  assert.equal("id" in body.segments[0], false);
});
