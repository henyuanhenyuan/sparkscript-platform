import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  AlertCircle,
  ArrowUpRight,
  CircleDashed,
  LoaderCircle,
} from "lucide-react";
export { can } from "./roles";

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : "请求失败，请重试。";
}

export function useLoad<T>(key: string, load: (signal: AbortSignal) => Promise<T>, keepOnRefresh = false, timeoutMs?: number) {
  const [nonce, setNonce] = useState(0);
  const [state, setState] = useState<{ key: string; data?: T; error?: string; pending?: boolean }>(
    { key, pending: true },
  );
  const loader = useRef(load);
  const active = useRef<{ key: string; controller: AbortController } | null>(null);
  loader.current = load;
  useEffect(() => {
    const controller = new AbortController();
    active.current = { key, controller };
    function showError(error: string) {
      setState((previous) => ({
        key, error, data: keepOnRefresh && previous.key === key ? previous.data : undefined,
      }));
    }
    const timeout = timeoutMs === undefined ? undefined : window.setTimeout(() => {
      if (controller.signal.aborted) return;
      controller.abort();
      showError("读取超时，请重试。");
    }, timeoutMs);
    setState((previous) => ({
      key, pending: true, data: keepOnRefresh && previous.key === key ? previous.data : undefined,
    }));
    async function read() {
      try {
        const data = await loader.current(controller.signal);
        if (!controller.signal.aborted) setState({ key, data });
      } catch (error) {
        if (!controller.signal.aborted) showError(errorText(error));
      } finally {
        window.clearTimeout(timeout);
        if (active.current?.controller === controller) active.current = null;
      }
    }
    void read();
    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [key, nonce, keepOnRefresh, timeoutMs]);
  const current = state.key === key ? state : undefined;
  return {
    data: current?.data,
    error: current?.error,
    pending: current ? Boolean(current.pending) : true,
    reload: useCallback(() => {
      setState((previous) => previous.key === key ? { ...previous, pending: true } : previous);
      setNonce((n) => n + 1);
    }, [key]),
    setData: (data: T) => {
      if (active.current?.key === key) active.current.controller.abort();
      setState({ key, data });
    },
    updateData: (update: (current: T) => T) =>
      setState((old) =>
        old.key === key && old.data !== undefined
          ? { ...old, data: update(old.data) }
          : old,
      ),
  };
}

export function usePageRead<T>(key: string, read: (signal: AbortSignal) => Promise<T>, keepOnRefresh = false) {
  return useLoad(key, read, keepOnRefresh, 12_000);
}

export type LoadResult<T> = ReturnType<typeof useLoad<T>>;

export function useAction() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const lock = useRef(false);
  async function run(work: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true;
    setPending(true);
    setError("");
    try {
      await work();
    } catch (e) {
      setError(errorText(e));
    } finally {
      lock.current = false;
      setPending(false);
    }
  }
  return { pending, error, run, clear: () => setError("") };
}

export function Problem({
  text,
  retry,
}: {
  text?: string;
  retry?: () => void;
}) {
  if (!text) return null;
  return (
    <div className="problem" role="alert">
      <AlertCircle size={17} />
      <span>{text}</span>
      {retry && <button onClick={retry}>重试</button>}
    </div>
  );
}
export function Loading() {
  return (
    <div className="loading" role="status">
      <LoaderCircle size={18} className="spin" />
      正在读取…
    </div>
  );
}
export function Empty({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <CircleDashed size={24} strokeWidth={1.5} />
      <strong>{title}</strong>
      {children && <p>{children}</p>}
    </div>
  );
}
export function Field({
  label,
  children,
  wide,
}: {
  label: string;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <label className={"field" + (wide ? " wide" : "")}>
      <span>{label}</span>
      {children}
    </label>
  );
}
export function isSafeFrameUrl(url?: string | null): url is string {
  if (!url) return false;
  return /^\/api\/research\//.test(url) || /^https?:\/\//i.test(url);
}
export function Source({
  url,
  children,
}: {
  url?: string;
  children?: ReactNode;
}) {
  if (!url || !/^https?:\/\//i.test(url)) return null;
  return (
    <a className="source" href={url} target="_blank" rel="noopener noreferrer">
      {children || "查看来源"}
      <ArrowUpRight size={13} />
    </a>
  );
}
export function Header({
  title,
  detail,
  action,
}: {
  title: string;
  detail?: string;
  action?: ReactNode;
}) {
  return (
    <header className="page-heading">
      <div>
        <h1>{title}</h1>
        {detail && <p>{detail}</p>}
      </div>
      {action}
    </header>
  );
}
export const value = (form: FormData, key: string) =>
  String(form.get(key) ?? "").trim();
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit", timeZone: "Asia/Shanghai",
});
const numberFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
export function fmtDate(date?: string) {
  const time = date ? Date.parse(date) : NaN;
  return Number.isNaN(time) ? "—" : dateFormat.format(time);
}
export const number = (v?: number | null) =>
  v == null ? "—" : numberFormat.format(v);
