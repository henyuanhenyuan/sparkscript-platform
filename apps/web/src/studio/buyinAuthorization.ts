export type BuyinSource = {
  mode:
    | "http"
    | "browser"
    | "snapshot"
    | "unconfigured"
    | "disabled"
    | "unavailable";
  ready: boolean;
  rankingMetric?: "gmv" | "settlement";
  reason: string;
  productId?: string | null;
  authenticated?: boolean;
  savedLoginAvailable?: boolean;
  bindingScope?: "template" | "product" | "snapshot" | "otherProduct" | "none";
  periodStart?: string;
  periodEnd?: string;
  periodLabel?: string;
  observedOn?: string;
  observedAt?: string;
  missingDescriptions?: number;
  partial?: boolean;
  availableRows?: number;
};
export type BuyinSetup = {
  status:
    | "idle"
    | "opening"
    | "waiting"
    | "checking"
    | "ready"
    | "error"
    | "cancelled";
  runId: string | null;
  taskId: string | null;
  desktopAvailable: boolean;
  remoteBrowser?: boolean;
  configured: boolean;
  message: string;
  productId?: string | null;
  legacyWindow?: boolean;
  savedLoginAvailable?: boolean;
  loginVerified?: boolean;
  loginExpired?: boolean;
  reusableSession?: boolean;
  existingWindow?: boolean;
  existingBrowserOnly?: boolean;
  reportBound?: boolean;
  reportMode?: "snapshot" | null;
  snapshotReady?: boolean;
  partial?: boolean;
  availableRows?: number | null;
  promotionPageUrl?: string | null;
  canOpenProduct?: boolean;
  readPending?: boolean;
  automaticRead?: boolean;
  automaticGmvAvailable?: boolean;
  canResumeRead?: boolean;
  pageIssue?: "network" | "rate_limit" | "permission" | null;
  canRetryPage?: boolean;
};
export const BUYIN_AUTHORIZE = "buyin:authorize";
export const BUYIN_AUTHORIZED = "buyin:authorized";

export function requestBuyinAuthorization() {
  window.dispatchEvent(new Event(BUYIN_AUTHORIZE));
}

export function promotionPage(setup?: BuyinSetup) {
  if (!setup?.promotionPageUrl || !windowActive(setup)) return null;
  try {
    const url = new URL(setup.promotionPageUrl);
    if (
      url.origin !== "https://buyin.jinritemai.com" ||
      url.username ||
      url.password
    )
      return null;
    return url.href;
  } catch {
    return null;
  }
}
export function windowActive(setup?: BuyinSetup) {
  return (
    setup?.status === "opening" ||
    setup?.status === "waiting" ||
    setup?.status === "checking"
  );
}
export function loginLabel(source?: BuyinSource, setup?: BuyinSetup) {
  if (source?.mode === "http") return "使用已配置的数据接口";
  if (setup?.loginExpired) return "百应商品接口要求重新登录";
  if (setup?.existingWindow && setup.loginVerified) return "已连接现有百应账号窗口";
  if (setup?.loginVerified) return "官方窗口登录已核验";
  if (windowActive(setup)) return "原窗口已打开，登录情况待核验";
  return "尚未确认官方登录";
}
export function retentionLabel(source?: BuyinSource, setup?: BuyinSetup) {
  if (setup?.existingWindow) return "沿用当前浏览器账号，切换商品继续使用";
  if (setup?.savedLoginAvailable === true)
    return setup.remoteBrowser ? "服务器已保存此管理员的专用会话" : "本机已保存此管理员的专用会话";
  if (setup?.savedLoginAvailable === false)
    return setup.remoteBrowser ? "服务器尚未保存此管理员的专用会话" : "本机尚未保存此管理员的专用会话";
  if (source?.mode !== "snapshot" && source?.authenticated === true)
    return "采集服务已有可用的登录状态";
  return "本机留存情况待核实";
}
export function bindingLabel(source?: BuyinSource, setup?: BuyinSetup) {
  if (source?.mode === "http" && source.ready) return "已配置本阶段数据接口";
  if (source?.mode === "snapshot")
    return source.ready
      ? "本期榜单快照可供本次读取"
      : "本期榜单快照待补完整原文";
  if (
    setup?.reportBound ||
    (source?.ready && source.bindingScope === "product")
  )
    return "本商品榜单已核对";
  if (source?.ready && source.bindingScope === "template")
    return "本商品可使用授权榜单模板";
  if (setup?.status === "checking") return "正在核对原窗口中的榜单";
  if (setup?.canResumeRead) return "上次读取中断，可恢复窗口后继续";
  if (source?.bindingScope === "otherProduct")
    return "已有其他商品的榜单，本商品待核对";
  if (source?.ready) return "来源可读取本商品榜单";
  if (source?.mode === "disabled") return "数据源已停用";
  if (!source || source.mode === "unavailable") return "榜单状态待核实";
  return "本商品榜单待核对";
}
