import { test } from "node:test";
import assert from "node:assert/strict";
import { buyinHandoff, savedBoardProgress } from "../src/studio/buyinHandoff.ts";

test("an empty task identifies who can connect the source or import the first report", () => {
  assert.match(
    buyinHandoff(0, "unconfigured", true, true),
    /0\/10.*打开百应并保存登录.*导入/,
  );
  assert.match(
    buyinHandoff(0, "unconfigured", false, true),
    /0\/10.*直接导入.*请 BOSS \/ ROOT 绑定/,
  );
  assert.match(
    buyinHandoff(0, "disabled", false, true),
    /停用.*请 BOSS \/ ROOT 启用/,
  );
  assert.match(buyinHandoff(0, "ready", false, true), /0\/10.*来源已就绪/);
});
test("saved rows show independent evidence gaps before the next collection's access conditions", () => {
  for (const manager of [true, false]) {
    for (const source of ["unconfigured", "unavailable", "checking", "savedWindow", "ready"]) {
      const text = buyinHandoff(0, source, manager, true, 4);
      assert.match(text, /精确成交 GMV 榜 0\/10.*结算金额榜 4\/10.*还需 6 条.*作品链接.*完整原文/);
      assert.doesNotMatch(text, /登录|授权|扫码|绑定/);
    }
  }
  assert.match(buyinHandoff(7, "permission", false, true, 4), /结算金额榜还需 6 条.*精确成交 GMV 榜还需 3 条/);
  assert.match(buyinHandoff(9, "checking", true, false), /精确成交 GMV 榜还需 1 条/);
  assert.match(savedBoardProgress("结算金额榜", 10), /已核实 10\/10.*完整原文/);
  assert.match(savedBoardProgress("结算金额榜", 9, true), /9\/10.*待补齐.*还需 1 条.*官方榜单原行/);
});
test("pending and failed source checks do not infer missing authorization", () => {
  for (const status of ["checking", "unknown", "unavailable"]) {
    const text = buyinHandoff(0, status, false, true);
    assert.doesNotMatch(text, /绑定|未授权|未登录/);
    assert.match(text, status === "checking" ? /正在检查/ : /无法核实/);
  }
  assert.match(
    buyinHandoff(0, "checking", true, false),
    /进入当前环节可查看来源状态/,
  );
});

test("the handoff distinguishes an open login window, saved session and unbound SKU", () => {
  assert.match(buyinHandoff(0, "windowOpen", true, true), /0\/10.*原百应窗口/);
  assert.match(
    buyinHandoff(0, "verifiedWindow", true, true),
    /0\/10.*登录已核验.*尚未留存/,
  );
  assert.match(
    buyinHandoff(0, "savedWindow", true, true),
    /已留存登录状态.*原窗口/,
  );
  assert.match(
    buyinHandoff(0, "savedLogin", false, true),
    /可用登录状态.*请 BOSS \/ ROOT 核对.*直接导入/,
  );
});
test("the waiting summary keeps network, rate limits and account permissions distinct", () => {
  assert.match(buyinHandoff(0, "network", true, true), /0\/10.*网络错误/);
  assert.match(
    buyinHandoff(0, "rate_limit", true, true),
    /限制了当前请求.*稍后/,
  );
  assert.match(buyinHandoff(0, "permission", true, true), /缺少页面权限/);
});
