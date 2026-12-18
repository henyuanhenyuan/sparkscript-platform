import { test } from "node:test";
import assert from "node:assert/strict";
import {
  loginLabel,
  retentionLabel,
  bindingLabel,
  windowActive,
  promotionPage,
} from "../src/studio/buyinAuthorization.ts";

test("current-window login, saved login and product binding remain independent", () => {
  const source = {
    mode: "unconfigured",
    ready: false,
    authenticated: false,
    bindingScope: "none",
  };
  const waiting = {
    status: "waiting",
    legacyWindow: true,
    loginVerified: false,
    savedLoginAvailable: false,
    reportBound: false,
  };
  assert.equal(windowActive(waiting), true);
  assert.match(loginLabel(source, waiting), /原窗口已打开.*待核验/);
  assert.match(retentionLabel(source, waiting), /尚未保存/);
  const verified = { ...waiting, loginVerified: true };
  assert.match(loginLabel(source, verified), /登录已核验/);
  assert.match(retentionLabel(source, verified), /尚未保存/);
  assert.match(bindingLabel(source, verified), /待核对/);
  const saved = { ...verified, savedLoginAvailable: true };
  assert.match(retentionLabel(source, saved), /本机已保存/);
  assert.match(bindingLabel(source, saved), /待核对/);
  assert.match(
    bindingLabel(source, { ...saved, reportBound: true }),
    /本商品榜单已核对/,
  );
});

test("an official API expiry supersedes cached window login", () => {
  assert.match(
    loginLabel(undefined, { status: "waiting", loginVerified: true, loginExpired: true }),
    /商品接口.*重新登录/,
  );
});

test("a connected existing browser is described without claiming exported credentials", () => {
  const setup = { status: "waiting", existingWindow: true, loginVerified: true, savedLoginAvailable: false };
  assert.match(loginLabel(undefined, setup), /已连接现有百应/);
  assert.match(retentionLabel(undefined, setup), /沿用当前浏览器账号/);
});

test("a service credential or previous product binding does not establish current login or SKU", () => {
  const source = {
    mode: "browser",
    authenticated: true,
    ready: false,
    bindingScope: "otherProduct",
  };
  assert.match(loginLabel(source), /尚未确认/);
  assert.match(retentionLabel(source), /采集服务已有/);
  assert.match(bindingLabel(source), /其他商品.*本商品待核对/);
  assert.match(
    bindingLabel({ ...source, ready: true, bindingScope: "template" }),
    /模板/,
  );
  assert.match(
    bindingLabel({ ...source, ready: true, bindingScope: "product" }),
    /本商品榜单已核对/,
  );
  assert.match(bindingLabel({ mode: "http", ready: true }), /接口/);
  assert.match(retentionLabel(), /待核实/);
});
test("a dated sales snapshot enables only this read and does not imply reusable browser credentials", () => {
  const source = {
    mode: "snapshot",
    bindingScope: "snapshot",
    ready: true,
    authenticated: true,
  };
  assert.match(bindingLabel(source), /本期榜单快照.*本次读取/);
  assert.match(retentionLabel(source), /待核实/);
  assert.match(bindingLabel({ ...source, ready: false }), /待补完整原文/);
});
test("the active window offers only the promotion URL returned for this item", () => {
  const verified =
    "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=800000001";
  assert.equal(
    promotionPage({ status: "waiting", promotionPageUrl: verified }),
    verified,
  );
  assert.equal(
    promotionPage({ status: "waiting", productId: "800000001" }),
    null,
  );
  assert.equal(
    promotionPage({ status: "idle", promotionPageUrl: verified }),
    null,
  );
  assert.equal(
    promotionPage({
      status: "waiting",
      promotionPageUrl: "https://example.test/",
    }),
    null,
  );
});
