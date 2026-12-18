import type { Research } from "./researchApi";
import {publicWorkUrl, rankingRows,rankingsProgress} from "./buyinRankings.ts";

export function dashboardEvidence(task: Research) {
  const videos = new Map(rankingRows(task).map(v => [v.id, v]));
  return task.points.flatMap(point => {
    for (const e of point.evidence || []) {
      const v = videos.get(e.videoId);
      if (v && (e.field === "description" || e.field === "transcript") && e.quote?.trim() && v[e.field]?.includes(e.quote)) {
        const work = publicWorkUrl(v);
        return [{label:point.label, quote:e.quote, url:work || v.sourceUrl, title:work ? v.title : "官方榜单来源 · " + v.title}];
      }
    }
    return [];
  });
}

export function dashboardNext(task: Research) {
  switch (task.step) {
    case "discovery": {
      const { total, missingHigh, missingOrdinary } = task.discovery;
      const shortage = (missingHigh ?? 0) + (missingOrdinary ?? 0);
      return { label:"查看商品采样", detail: "当前已收录 " + total + " 条带货视频。" +
        (shortage ? "样本还缺高赞 " + (missingHigh ?? 0) + " 条、普通 " + (missingOrdinary ?? 0) + " 条。" : "可补充同款、相似商品的视频来源和匹配依据。") };
    }
    case "buyin": return {label:"补充百应榜单", detail:rankingsProgress(task) + "。任一榜单独收齐十条同商品视频和原文后可分析卖点。"};
    case "analysis": return {label:"分析商品卖点", detail:"核对本期百应视频的描述或口播转写，确定主卖点与辅助卖点。"};
    case "benchmarks": return {label:"检索与筛选对标", detail:"已收集 " + task.benchmarks.length + "/" + task.candidateCount + " 条本轮对标，人工采用 " + task.acceptedIds.length + " 条。"};
    case "script": return {label:"查看脚本生成材料", detail:"已采用 " + task.acceptedIds.length + " 条对标。打开任务可以生成、比较和采用脚本候选。"};
    case "complete": return {label:"查看已入库脚本", detail:"本期脚本已入库，可回看采用的对标和对应稿件。"};
  }
}
