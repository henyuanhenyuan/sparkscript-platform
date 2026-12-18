import { useEffect, useState, type MouseEvent } from "react";
import { api, triggerUnauthorized } from "../core/api";
import { Problem, useAction } from "./shared";

type Command =
  | { kind: "click"; x: number; y: number }
  | { kind: "key"; value: "Enter" | "Backspace" }
  | { kind: "text"; value: string };

const endpoint = "/api/buyin/setup";
const frameWidth = 1200;
const frameHeight = 800;
const fullFrame = { x: 0, y: 0, width: frameWidth, height: frameHeight };
type Screen = { image: string; region: typeof fullFrame };

function frameRegion(header: string | null) {
  if (header === null) return fullFrame;
  const values = header.split(",");
  const [x, y, width, height] = values.map(Number);
  if (values.length !== 4 || !values.every((value) => /^\d+$/.test(value.trim())) ||
      width < 1 || height < 1 || x + width > frameWidth || y + height > frameHeight) {
    throw new Error("无法读取百应扫码画面的显示范围。");
  }
  return { x, y, width, height };
}

function asDataUrl(blob: Blob) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

export function BuyinRemoteWindow({ taskId, runId, canOperate, productId }: {
  taskId: string;
  runId: string;
  canOperate: boolean;
  productId?: string;
}) {
  const [screen, setScreen] = useState<Screen>();
  const [error, setError] = useState("");
  const action = useAction();

  useEffect(() => {
    const controller = new AbortController();
    let next: ReturnType<typeof setTimeout>;
    const query = new URLSearchParams({ taskId, runId });
    const poll = async () => {
      if (document.visibilityState === "hidden") {
        if (!controller.signal.aborted) next = setTimeout(poll, 3000);
        return;
      }
      try {
        const response = await fetch(`${endpoint}/frame?${query}`, {
          signal: controller.signal,
          cache: "no-store",
          credentials: "same-origin",
        });
        if (response.status === 401) {
          triggerUnauthorized();
          if (!controller.signal.aborted) {
            setScreen(undefined);
            setError("登录已过期，请重新登录。");
          }
          return;
        }
        if (!response.ok) throw new Error("无法读取百应授权窗口，请核对登录状态或重新打开窗口。");
        if (response.status !== 204) {
          const region = frameRegion(response.headers.get("X-Buyin-Frame-Region"));
          const image = await asDataUrl(await response.blob());
          if (!controller.signal.aborted) setScreen({ image, region });
        } else if (!controller.signal.aborted) {
          setScreen(undefined);
        }
        if (!controller.signal.aborted) setError("");
      } catch (failure) {
        if (!controller.signal.aborted) {
          setScreen(undefined);
          setError(failure instanceof Error ? failure.message : "无法读取百应授权窗口。");
        }
      }
      if (!controller.signal.aborted) next = setTimeout(poll, 1000);
    };
    void poll();
    return () => {
      controller.abort();
      clearTimeout(next);
    };
  }, [taskId, runId]);

  const disabled = !canOperate || !screen || action.pending;
  function send(command: Command) {
    if (disabled) return;
    return action.run(async () => {
      await api.post(`${endpoint}/input`, { taskId, runId, command });
    });
  }

  function click(event: MouseEvent<HTMLButtonElement>) {
    if (!screen || !event.detail) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    if (bounds.width <= 0 || bounds.height <= 0) return;
    const { x: left, y: top, width, height } = screen.region;
    const x = left + Math.min(width - 1, Math.max(0, Math.floor((event.clientX - bounds.left) / bounds.width * width)));
    const y = top + Math.min(height - 1, Math.max(0, Math.floor((event.clientY - bounds.top) / bounds.height * height)));
    void send({ kind: "click", x, y });
  }

  return (
    <section aria-label="百应官方授权窗口">
      {screen ? (
        <>
          <button type="button" aria-label={productId ? "操作百应商品页面" : "操作百应扫码页面"}
            disabled={disabled} onClick={click}
            onKeyDown={(event) => {
              if (event.key === "Enter" || (productId && event.key === "Backspace")) {
                event.preventDefault();
                void send({ kind: "key", value: event.key });
              }
            }} className="buyin-authorization-preview" style={{ maxWidth: screen.region.width }}>
            <img src={screen.image} alt={productId ? "百应官方商品页面" : "百应官方扫码页面"}
              width={screen.region.width} height={screen.region.height} draggable={false} />
          </button>
          {productId && (
            <button type="button" disabled={disabled} onClick={() => send({ kind: "text", value: productId })}>
              填入本期商品编号
            </button>
          )}
        </>
      ) : !error && <p role="status">{productId ? "正在加载百应商品页面…" : "正在等待百应二维码…"}</p>}
      <Problem text={error || action.error} />
    </section>
  );
}
