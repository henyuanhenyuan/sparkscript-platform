import type { Step } from "./researchApi";

export const stageLabels: Record<Step, string> = {
  discovery: "近三个月同商品挂车视频采样",
  buyin: "巨量百应商品视频 GMV 前十",
  analysis: "视频卖点提炼与原文对照",
  benchmarks: "全网同品类卖点对标",
  script: "脚本生成",
  complete: "已入脚本库",
};
