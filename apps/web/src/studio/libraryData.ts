import * as client from "../core/api";
import type {
  CreatorRecord,
  HookRecord,
  MemoryRecord,
  ScriptRecord,
} from "../core/types";
import { fmtDate } from "./shared";

export type Library = "scripts" | "creators" | "memory" | "hooks";
type ScriptListRow = Pick<
  ScriptRecord,
  "id" | "title" | "product" | "creator" | "status" | "version"
> & { speechText: string };
export const libraries: Record<
  Library,
  {
    title: string;
    detail: string;
    kind: "script" | "creator" | "memory" | "hook";
  }
> = {
  scripts: {
    title: "脚本库",
    detail: "新建、编辑和审核团队脚本，查看分镜与引用来源。",
    kind: "script",
  },
  creators: {
    title: "达人库",
    detail: "维护达人档案、创作风格与代表视频。",
    kind: "creator",
  },
  memory: {
    title: "团队记忆",
    detail: "按团队、商品或达人保存写作经验。",
    kind: "memory",
  },
  hooks: {
    title: "爆款开头库",
    detail: "收录视频开头原句、声画设计和适用品类。",
    kind: "hook",
  },
};
export const scriptLabels = {
  needs_work: "待完善",
  in_review: "审核中",
  revision_ready: "待确认",
  approved: "已确认",
  rejected: "已拒绝",
};
export const scopeLabels = {
  global: "全团队",
  product: "指定商品",
  creator: "指定达人",
};
export type Asset = {
  id: string;
  revision: number;
  title: string;
  subtitle: string;
  body: string;
  meta: string;
  href?: string;
  urls?: string[];
  memory?: MemoryRecord;
  creator?: CreatorRecord;
  hook?: HookRecord;
};

export async function assets(
  tab: Library,
  archived: boolean,
  signal: AbortSignal,
): Promise<Asset[]> {
  const status = archived ? "archived" : "active";
  if (tab === "scripts")
    return (
      await client.api.get<{ scripts: ScriptListRow[] }>("/api/scripts?view=compact", signal)
    ).scripts.map((s) => ({
      id: s.id,
      revision: s.version,
      title: s.title,
      subtitle: [s.product, s.creator].filter(Boolean).join(" · "),
      body: s.speechText,
      meta: scriptLabels[s.status],
      href: "/knowledge/scripts/" + encodeURIComponent(s.id),
    }));
  if (tab === "memory")
    return (await client.getMemories({ status }, signal)).memories.map((m) => ({
      id: m.id,
      revision: m.revision,
      title: m.title,
      subtitle: [scopeLabels[m.scope], m.scopeValue]
        .filter(Boolean)
        .join(" · "),
      body: m.content,
      meta: fmtDate(m.updatedAt),
      memory: m,
    }));
  if (tab === "creators")
    return (await client.getCreators({ status }, signal)).creators.map((c) => ({
      id: c.id,
      revision: c.revision,
      title: c.name,
      subtitle: [c.platform, c.category].filter(Boolean).join(" · "),
      body: [c.summary, c.style, c.notes].filter(Boolean).join("\n\n"),
      meta: c.tags?.join(" · ") || "",
      urls: [c.profileUrl, ...c.videoUrls].filter(Boolean),
      creator: c,
    }));
  const { hooks } = await client.getHooks({ status: archived ? "archived" : "current" }, signal);
  return hooks.map((h) => ({
    id: h.id,
    revision: h.revision,
    title: h.title,
    subtitle: [h.sourceProduct, h.creator].filter(Boolean).join(" · "),
    body: [
      h.openingText,
      h.visualNotes,
      h.audioNotes,
      h.whyItWorks,
      h.suitableFor,
    ]
      .filter(Boolean)
      .join("\n\n"),
    meta:
      h.status === "ready"
        ? "已拆解"
        : h.status === "archived"
          ? "已归档"
          : "待拆解",
    urls: [h.sourceUrl],
    hook: h,
  }));
}
