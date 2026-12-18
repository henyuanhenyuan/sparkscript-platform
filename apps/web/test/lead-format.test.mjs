import test from "node:test";
import assert from "node:assert/strict";
import { canClassifyLead } from "../src/studio/leadFormat.ts";

test("manual video classification needs a supported product relationship, date and actual likes", () => {
  const v = {
    productRelation: "same",
    publishedAt: "2026-12-02",
    likes: 0,
    format: null,
  };
  assert.equal(canClassifyLead(v), true);
  assert.equal(
    canClassifyLead({ ...v, productRelation: "similar", likes: 5000 }),
    true,
  );
  for (const change of [
    { productRelation: "unknown" },
    { productRelation: undefined, matchType: "same_product" },
    { publishedAt: "" },
    { publishedAt: "invalid" },
    { likes: null },
    { likes: "0" },
    { format: "真人口播" },
  ])
    assert.equal(canClassifyLead({ ...v, ...change }), false);
});
