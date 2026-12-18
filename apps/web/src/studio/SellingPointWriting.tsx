import type { Point } from "./researchApi";

export function SellingPointWriting({ brief }: { brief?: Point["writingBrief"] }) {
  if (!brief) return null;
  if (brief.status === "needs_verification") {
    return <p className="hint"><strong>待核实</strong> · {brief.missing}</p>;
  }
  return (
    <dl aria-label="卖点写稿要点">
      <dt>人群和场景</dt>
      <dd>{brief.audience} · {brief.scene}</dd>
      <dt>遇到的问题</dt>
      <dd>{brief.problem}</dd>
      <dt>产品细节和用法</dt>
      <dd>{brief.detail}</dd>
      <dt>可感受到的收益</dt>
      <dd>{brief.benefit}</dd>
      <dt>口播示例</dt>
      <dd>{brief.speech}</dd>
      <dt>演示动作</dt>
      <dd>{brief.visual}</dd>
    </dl>
  );
}
