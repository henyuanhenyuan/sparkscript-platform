import { ShoppingBag } from "lucide-react";
import type { ProductCard } from "../core/types";
import { isDouyinVideo } from "./cartCounts";
import { Source } from "./shared";

export function ProductCards({
  cards = [],
  checked,
  anchorLookupComplete,
  platform,
  videoUrl,
  explicitLinks = false,
}: {
  cards?: ProductCard[];
  checked?: boolean;
  anchorLookupComplete?: boolean;
  platform?: string;
  videoUrl?: string;
  explicitLinks?: boolean;
}) {
  const douyin =
    isDouyinVideo(platform, videoUrl) ||
    (!platform && cards.some((c) => c.source === "video_anchor"));
  const anchors = douyin
    ? cards.filter((c) => c.source === "video_anchor")
    : [];
  const links = douyin
    ? cards.filter((c) => !anchors.includes(c))
    : cards;
  const nativeChecked = anchorLookupComplete || (checked && (!explicitLinks || !links.length));
  const emptyText = douyin
    ? nativeChecked
      ? "小黄车已核验 · 来源未显示商品卡"
      : "小黄车待核验"
    : checked
      ? "已核验 · 来源未显示购买链接"
      : "商品购买链接待核验";
  function group(items: ProductCard[], native: boolean) {
    if (!items.length) return null;
    const name = native ? "该视频的小黄车" : "视频关联的商品购买链接";
    return (
      <div className="video-carts" aria-label={name}>
        <small>
          <ShoppingBag size={13} />
          {name} · {items.length} 个
        </small>
        <ul>
          {items.map((card, i) => (
            <li key={i} className={native && card.matched ? "matched" : ""}>
              {native && card.matched && (
                <span className="pill">同一商品 SKU</span>
              )}
              {card.source === "publisher_link" && <small>发布者附链</small>}
              {card.source === "authorized_report" && <small>报告所附商品链接</small>}
              {card.url && /^https?:\/\//i.test(card.url) ? (
                <Source url={card.url}>
                  {explicitLinks && "打开商品 · "}
                  {card.title ||
                    card.productId ||
                    (native ? "商品卡 " : "购买链接 ") + (i + 1)}
                </Source>
              ) : (
                <span>{card.title || card.productId || "商品 " + (i + 1)}</span>
              )}
              {card.title && card.productId && (
                <small>商品 ID {card.productId}</small>
              )}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return (
    <>
      {(douyin ? !anchors.length : !links.length) && (
        <small className="cart-pending">
          <ShoppingBag size={13} />
          {emptyText}
        </small>
      )}
      {group(anchors, true)}
      {group(links, false)}
    </>
  );
}
