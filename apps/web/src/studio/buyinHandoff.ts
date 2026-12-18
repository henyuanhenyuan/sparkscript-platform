import { stageLabels } from "./stageLabels.ts";

export type BuyinAvailability =
  | "checking"
  | "unknown"
  | "ready"
  | "windowOpen"
  | "verifiedWindow"
  | "savedWindow"
  | "savedLogin"
  | "snapshotIncomplete"
  | "remoteReady"
  | "remoteScan"
  | "remoteReading"
  | "remoteMissingProduct"
  | "remoteMissingRanking"
  | "remoteLegacy"
  | "network"
  | "rate_limit"
  | "permission"
  | "unconfigured"
  | "disabled"
  | "unavailable";

export function savedBoardProgress(name: string, count: number, official = false) {
  const evidence = official ? "官方榜单原行及完整原文" : "作品链接和完整原文";
  if (count >= 10)
    return name + "已核实 10/10 条" + evidence + "。";
  return (
    name + "已核实 " + count + "/10 条，待补齐，还需 " + (10 - count) +
    " 条同一统计期的" + evidence + "。"
  );
}

export function buyinHandoff(
  count: number,
  availability: BuyinAvailability,
  manager: boolean,
  viewing: boolean,
  settlementCount = 0,
  official = false,
) {
  const progress =
    "本商品精确成交 GMV 榜 " +
    count +
    "/10 条，结算金额榜 " +
    settlementCount +
    "/10 条。";
  const onward =
    "任一榜单独收齐十条同商品视频与完整原文后，任务会自动进入第 3 步「" + stageLabels.analysis + "」。";
  if (settlementCount >= 10 || count >= 10)
    return progress + "已有完整榜单，可继续第 3 步「" + stageLabels.analysis + "」。";
  if (availability === "remoteReady")
    return progress + "可继续在后台读取官方榜单。百应需要授权时，请完成扫码。" + onward;
  if (availability === "remoteScan")
    return progress + "远程百应授权窗口等待扫码或重新登录。扫码完成后将继续读取本商品榜单。" + onward;
  if (availability === "remoteReading")
    return progress + "正在百应授权窗口读取本商品榜单，请稍候。";
  if (availability === "remoteLegacy")
    return progress + "可导入本商品同一统计期的官方结算金额榜或成交 GMV 榜。";
  if (settlementCount || count) {
    const missing = [
      settlementCount && "结算金额榜还需 " + (10 - settlementCount) + " 条",
      count && "精确成交 GMV 榜还需 " + (10 - count) + " 条",
    ].filter(Boolean).join("，");
    const evidence = official ? "官方榜单原行及完整原文" : "作品链接和完整原文";
    return progress + missing + "。请补入同一统计期的" + evidence + "。" + onward;
  }
  if (availability === "network")
    return (
      progress +
      "百应原窗口遇到网络错误。请查看下方的恢复操作，或导入本商品的结算金额榜或成交 GMV 榜。"
    );
  if (availability === "rate_limit")
    return (
      progress +
      "百应限制了当前请求。请按官方页面提示稍后操作，或导入已获授权的逐视频榜单。"
    );
  if (availability === "permission")
    return (
      progress +
      "当前百应身份缺少页面权限。可使用有权查看本商品榜单的账号，或导入已获授权的逐视频榜单。"
    );
  if (availability === "checking")
    return (
      progress +
      (viewing ? "正在检查自动读取来源。" : "进入当前环节可查看来源状态。")
    );
  if (availability === "unknown" || availability === "unavailable")
    return (
      progress +
      "暂时无法核实自动读取来源。可导入百应报告，或稍后重试来源检查。"
    );
  if (availability === "snapshotIncomplete")
    return (
      progress +
      "已有本期榜单快照，仍需补齐视频原文。可导入含完整原文的本商品报告。" +
      onward
    );
  if (availability === "ready")
    return (
      progress + "来源已就绪，可继续读取榜单或导入本商品的完整报告。" + onward
    );
  if (availability === "windowOpen")
    return (
      progress +
      "本商品榜单仍待核对。保持原百应窗口，在商品推广详情的“带货内容”中选择视频和近30天，再回来核对。"
    );
  if (availability === "verifiedWindow")
    return (
      progress +
      "原窗口登录已核验，本机尚未留存该会话。请在商品推广详情的“带货内容”中选择视频和近30天，再回到这里核对。" +
      onward
    );
  if (availability === "savedWindow")
    return (
      progress +
      "本机已留存登录状态。请在原窗口进入商品“带货内容”，选择视频和近30天，再回到这里核对。" +
      onward
    );
  if (availability === "savedLogin")
    return (
      progress +
      (manager
        ? "已有可用登录状态，接下来核对本商品带货内容中的逐视频榜单。"
        : "已有可用登录状态，请 BOSS / ROOT 核对本商品榜单，或直接导入报告。") +
      onward
    );
  if (availability === "disabled")
    return (
      progress +
      (manager
        ? "数据源已停用，可导入百应报告，或在“管理数据源”中启用。"
        : "数据源已停用，可导入百应报告，或请 BOSS / ROOT 启用数据源。")
    );
  return (
    progress +
    (manager
      ? "可点击“打开百应并保存登录”，也可以导入本商品的百应报告。"
      : "可以直接导入百应报告。需要自动读取时，请 BOSS / ROOT 绑定本商品的榜单。")
  );
}
