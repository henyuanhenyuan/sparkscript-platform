import assert from "node:assert/strict";
import test from "node:test";
import { cartCounts, benchmarkPending } from "../src/studio/cartCounts.ts";

test("cart status counts unique Douyin videos and carries the strongest observed evidence", () => {
  const row = (url, fields = {}) => ({ url, platform: "抖音", ...fields });
  const rows = [
    row("https://www.douyin.com/video/123?from=share"),
    row("https://www.douyin.com/?modal_id=123", {
      productCards: [{ url: "https://example.test/card" }],
    }),
    row("https://www.iesdouyin.com/share/video/456", {
      cardChecked: true,
      productCards: [],
    }),
    row("https://www.douyin.com/video/456"),
    row("https://www.douyin.com/video/789"),
    row("https://v.douyin.com/short/"),
    row("https://other.test/video/000", { platform: "其他" }),
    row("invalid"),
  ];
  assert.deepEqual(cartCounts(rows), {
    total: 4,
    found: 1,
    empty: 1,
    pending: 2,
    actionable: 1,
  });
});
test("an empty card array alone never completes a lookup", () => {
  assert.deepEqual(
    cartCounts([
      {
        url: "https://www.douyin.com/video/10",
        platform: "抖音",
        productCards: [],
      },
    ]),
    { total: 1, found: 0, empty: 0, pending: 1, actionable: 1 },
  );
});
test("a benchmark lookup uses the current batch and respects a completed empty result", () => {
  const checked = {url: "https://www.douyin.com/video/12", platform: "抖音", cardChecked:true, productCards:[]};
  const other = {url: "https://www.bilibili.com/video/BV11", platform: "哔哩哔哩"};
  const due = {url: "https://www.douyin.com/video/14", platform: "抖音"};
  assert.equal(benchmarkPending({benchmarks:[checked,other]}), null);
  assert.equal(benchmarkPending({benchmarks:[checked,other,due]}), null);
  assert.equal(benchmarkPending({benchmarks:[due,due], benchmarkCartPending:0}), 0);
  assert.equal(benchmarkPending({benchmarks:[due], benchmarkCartPending:2}), 2);
  assert.equal(benchmarkPending({benchmarkCartPending:0, benchmarkLinkedPending:8}, "benchmark_linked"), 8);
  assert.equal(benchmarkPending({benchmarkCartPending:8, benchmarkLinkedPending:0}, "benchmark_linked"), 0);
  assert.equal(benchmarkPending({benchmarkCartPending:8}, "benchmark_linked"), null);
});
test("a publisher-provided purchase link does not establish a Douyin cart", () => {
  assert.deepEqual(
    cartCounts([
      {
        url: "https://www.douyin.com/video/10",
        platform: "抖音",
        productCards: [
          { source: "publisher_link", url: "https://example.test/product" },
        ],
      },
    ]),
    { total: 1, found: 0, empty: 0, pending: 1, actionable: 1 },
  );
});
