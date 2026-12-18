import type { ProductCard } from "../core/types";
const douyinHost = (host: string) =>
  /(^|\.)(?:iesdouyin|douyin)\.com$/i.test(host);
export function isDouyinVideo(platform?: string, url?: string) {
  if (platform?.trim() === "抖音") return true;
  try {
    return douyinHost(new URL(url || "").hostname);
  } catch {
    return false;
  }
}

type CartVideo = {
  url: string;
  platform: string;
  productCards?: ProductCard[];
  cardChecked?: boolean;
};

export function benchmarkPending(
  task: {benchmarkCartPending?: number; benchmarkLinkedPending?: number},
  action: "benchmark_carts" | "benchmark_linked" = "benchmark_carts",
) {
  const pending = action === "benchmark_linked" ? task.benchmarkLinkedPending : task.benchmarkCartPending;
  return typeof pending === "number" && Number.isInteger(pending) && pending >= 0 ? pending : null;
}

export function cartCounts(videos: CartVideo[]) {
  const all = new Map<
    string,
    { found: boolean; checked: boolean; canLookUp: boolean }
  >();
  for (const video of videos) {
    let link: URL;
    try {
      link = new URL(video.url);
    } catch {
      continue;
    }
    if (!["https:", "http:"].includes(link.protocol)) continue;
    const dyHost = douyinHost(link.hostname);
    if (!dyHost && video.platform?.trim() !== "抖音") continue;
    const modal = link.searchParams.get("modal_id") || "";
    const id =
      dyHost &&
      (link.pathname.match(/\/(?:share\/)?video\/(\d+)(?:\/|$)/)?.[1] ||
        (/^\d+$/.test(modal) ? modal : ""));
    link.hash = "";
    const key = id || link.href;
    const existing = all.get(key);
    all.set(key, {
      canLookUp: !!id,
      found:
        !!video.productCards?.some((c) => c.source !== "publisher_link") ||
        !!existing?.found,
      checked: video.cardChecked === true || !!existing?.checked,
    });
  }
  let found = 0,
    empty = 0,
    pending = 0,
    actionable = 0;
  for (const video of all.values()) {
    if (video.found) found++;
    else if (video.checked) empty++;
    else {
      pending++;
      if (video.canLookUp) actionable++;
    }
  }
  return { total: all.size, found, empty, pending, actionable };
}
