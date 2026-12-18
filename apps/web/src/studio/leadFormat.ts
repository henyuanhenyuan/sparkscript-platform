import type { Research } from "./researchApi";
type Report = NonNullable<NonNullable<Research["sourceReports"]>["discovery"]>;
export type DiscoveryLead = NonNullable<Report["leads"]>[number];

export function canClassifyLead(lead: DiscoveryLead) {
  return (
    (lead.productRelation === "same" || lead.productRelation === "similar") &&
    !lead.format?.trim() &&
    Boolean(
      lead.publishedAt && Number.isFinite(Date.parse(lead.publishedAt)),
    ) &&
    typeof lead.likes === "number" &&
    Number.isInteger(lead.likes) &&
    lead.likes >= 0
  );
}
