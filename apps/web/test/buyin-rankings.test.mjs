import { test } from "node:test";
import assert from "node:assert/strict";
import {
  basis,
  rankingRows,
  exactGmvCents,
  rankingPeriod,
  publicWorkUrl,
  rankingLinkProgress,
  yuanText,
} from "../src/studio/buyinRankings.ts";
import { generationState } from "../src/studio/generationState.ts";
import { frontier, requirements } from "../src/studio/stageAccess.ts";

test("settlement bands and sales volumes never become exact deal amounts", () => {
  assert.equal(
    exactGmvCents({ settlementAmountText: "1万–5万", salesVolumeText: "50+" }),
    null,
  );
  assert.equal(
    exactGmvCents({ settlementAmount: "2000.00", salesVolume: 16 }),
    null,
  );
  assert.equal(exactGmvCents({ gmvCents: 0 }), 0n);
  assert.equal(exactGmvCents({ gmv: 1.03 }), 103n);
  assert.equal(
    exactGmvCents({ gmvCents: "900719925474099301" }),
    900719925474099301n,
  );
  assert.equal(yuanText(123456n), "¥1,234.56");
});
const rows = Array.from({ length: 10 }, (_, i) => ({
  id: "s" + i,
  transcript: "原文" + i,
}));
test("official sorted rows and verified links are separate; official source URLs never become work links", () => {
  const sourceUrl = "https://buyin.jinritemai.com/dashboard/servicehall/product/detail";
  const url = "https://www.douyin.com/video/7710593640448610161";
  const row = { evidenceType: "official_report_row", officialRowId: "r1", sourceUrl };
  assert.equal(publicWorkUrl({ ...row, url, linkStatus: "pending" }), undefined);
  assert.equal(publicWorkUrl({ ...row, url: null, linkStatus: "pending" }), undefined);
  assert.equal(publicWorkUrl({ ...row, url: sourceUrl, linkStatus: "verified" }), undefined);
  assert.equal(publicWorkUrl({ ...row, url: "https://www.douyin.com/user/example", linkStatus: "verified" }), undefined);
  assert.equal(publicWorkUrl({ ...row, url }), undefined);
  assert.equal(publicWorkUrl({ ...row, url, linkStatus: "verified" }), url);
  assert.equal(publicWorkUrl({ url }), url);
  assert.equal(publicWorkUrl({ url: sourceUrl }), undefined);
  const ten = rows.map((r, i) => ({ ...r, ...row, url: i < 4 ? url.replace(/\d{2}$/, String(20+i)) : null, linkStatus: i < 4 ? "verified" : "pending" }));
  assert.equal(rankingLinkProgress(ten), "官方榜单 10 条，已核实作品链接 4/10。");
  assert.equal(rankingLinkProgress([{url}]), "本榜已收录 1 条，已核实作品链接 1/1。");
  assert.equal(rankingLinkProgress([]), "");
});
test("relative official period records only the observed read date without guessing calendar bounds", () => {
  assert.equal(
    rankingPeriod({ periodLabel: "近30天", observedOn: "2026-12-02" }),
    "近30天 · 2026年12月2日读取",
  );
  assert.equal(
    rankingPeriod({
      periodStart: "2026-11-02",
      periodEnd: "2026-12-01",
      periodLabel: "近30天",
    }),
    "2026-11-02 至 2026-12-01",
  );
});
const task = {
  step: "buyin",
  discovery: { total: 0, ready: false },
  buyin: [],
  points: [],
  category: "茶",
  acceptedIds: [],
  benchmarks: [],
  reviewed: false,
};
test("each leaderboard must independently supply ten rows and preserve the analyzed board", () => {
  assert.equal(
    frontier(
      requirements({
        ...task,
        buyin: rows.slice(0, 5),
        settlement: rows.slice(5),
      }),
    ),
    "buyin",
  );
  assert.equal(
    frontier(requirements({ ...task, settlement: rows })),
    "analysis",
  );
  assert.equal(basis({ ...task, settlement: rows }), "settlement");
  const both = {
    ...task,
    buyin: rows.map((v) => ({ ...v, id: "g" + v.id })),
    settlement: rows,
  };
  assert.equal(rankingRows({ ...both, analysisBasis: "gmv" })[0].id, "gs0");
  assert.equal(
    rankingRows({ ...both, analysisBasis: "settlement" })[0].id,
    "s0",
  );
  const points = [0, 1, 2].map((i) => ({
    label: "卖点" + i,
    evidence: [{ field: "transcript", videoId: "s" + i, quote: "原文" + i }],
  }));
  assert.equal(basis(both),"settlement");
  assert.equal(basis({...both,points}),"gmv");
  assert.equal(
    generationState({ ...both, analysisBasis: "settlement", points })
      .sourcedPoints,
    3,
  );
  assert.equal(
    generationState({ ...both, analysisBasis: "gmv", points }).sourcedPoints,
    0,
  );
});
