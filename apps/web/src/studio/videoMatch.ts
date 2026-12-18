import type { MatchEvidence } from "./researchApi";

const labels = {
  same_product: "同款商品",
  similar_product: "相似商品",
  similar_content: "相似内容",
};
export const matchLabel = (type: MatchEvidence["matchType"]) =>
  type ? labels[type] : "";
