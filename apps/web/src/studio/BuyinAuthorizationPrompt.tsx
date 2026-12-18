import { ScanLine } from "lucide-react";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { api } from "../core/api";
import { BuyinRemoteWindow } from "./BuyinRemoteWindow";
import { BUYIN_AUTHORIZE, BUYIN_AUTHORIZED, windowActive, type BuyinSetup } from "./buyinAuthorization";
import { errorText, Problem } from "./shared";
import "./buyinAuthorization.css";

type Authorization = BuyinSetup & { supported: boolean; authorized: boolean };
const endpoint = "/api/buyin/setup/authorization";
const deferralKey = (userId: string) => `buyin-authorization-deferred:${userId}`;

function authorizationDeferred(userId: string) {
  try {
    return window.sessionStorage.getItem(deferralKey(userId)) === "1";
  } catch {
    return false;
  }
}

export function setBuyinAuthorizationDeferred(userId: string, deferred: boolean) {
  try {
    if (deferred) window.sessionStorage.setItem(deferralKey(userId), "1");
    else window.sessionStorage.removeItem(deferralKey(userId));
  } catch { /* The dialog remains usable when storage is unavailable. */ }
}

export function BuyinAuthorizationPrompt({ userId }: { userId: string }) {
  const [dialog, setDialog] = useState<{ initial?: Authorization }>();
  const probe = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    function open() {
      controller.abort();
      setBuyinAuthorizationDeferred(userId, false);
      // An existing-window deployment attaches the user's own browser. A QR
      // dialog here would be misleading and must never open a second browser.
      probe.current?.abort();
      const current = new AbortController();
      probe.current = current;
      void api.get<Authorization>(endpoint, current.signal).then((initial) => {
        if (current.signal.aborted) return;
        if (initial.authorized) {
          window.dispatchEvent(new Event(BUYIN_AUTHORIZED));
          return;
        }
        if (initial.supported && !initial.existingBrowserOnly) {
          setDialog({ initial });
        }
      }, () => {
        if (!current.signal.aborted) setDialog({});
      });
    }
    window.addEventListener(BUYIN_AUTHORIZE, open);
    if (!authorizationDeferred(userId)) {
      void api.get<Authorization>(endpoint, controller.signal).then((initial) => {
        if (!controller.signal.aborted && initial.supported && !initial.authorized && !initial.existingBrowserOnly) {
          setDialog({ initial });
        }
      }, () => { /* A failed background check should not interrupt working in the studio. */ });
    }
    return () => {
      controller.abort();
      probe.current?.abort();
      window.removeEventListener(BUYIN_AUTHORIZE, open);
    };
  }, [userId]);

  const close = useCallback((defer: boolean) => {
    if (defer) setBuyinAuthorizationDeferred(userId, true);
    setDialog(undefined);
  }, [userId]);

  return dialog && <AuthorizationDialog initial={dialog.initial} close={close} />;
}

function AuthorizationDialog({ initial, close }: { initial?: Authorization; close: (defer: boolean) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const description = useId();
  const [setup, setSetup] = useState<Authorization>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;

    async function check(start: boolean) {
      try {
        let next = (start && attempt === 0 && initial) || await api.get<Authorization>(endpoint, controller.signal);
        if (controller.signal.aborted) return;
        if (start && next.supported && !next.authorized && !(windowActive(next) && next.taskId && next.runId)) {
          next = await api.post<Authorization>(endpoint, {});
        }
        if (controller.signal.aborted) return;
        if (next.authorized) {
          close(false);
          window.dispatchEvent(new Event(BUYIN_AUTHORIZED));
          return;
        }
        setSetup(next);
        setError("");
        if (!next.supported || !windowActive(next)) return;
      } catch (failure) {
        if (controller.signal.aborted) return;
        setError(errorText(failure));
        if (start) return;
      }
      timer = window.setTimeout(
        () => void check(false),
        document.visibilityState === "hidden" ? 4500 : 1500,
      );
    }

    queueMicrotask(() => { if (!controller.signal.aborted) void check(true); });
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [attempt, close, initial]);

  const active = setup && windowActive(setup);
  const issue = setup && !setup.supported ? "当前部署未开启百应扫码授权。"
    : setup && !active ? setup.message || "百应授权窗口已关闭，请重试。" : "";

  function retry() {
    setError("");
    setSetup(undefined);
    setAttempt((current) => current + 1);
  }

  return (
    <dialog className="buyin-authorization-dialog" ref={dialog} aria-labelledby={title} aria-describedby={description}
      onCancel={(event) => { event.preventDefault(); close(true); }}>
      <header>
        <h2 id={title}><ScanLine size={22} aria-hidden="true" /> 百应扫码授权</h2>
        <p id={description}>使用抖音扫一扫，并在手机上确认授权。核验通过后弹窗会自动关闭。</p>
      </header>
      <div className="buyin-authorization-content">
        {active && setup?.taskId && setup.runId ? (
          <BuyinRemoteWindow key={setup.runId} taskId={setup.taskId} runId={setup.runId} canOperate={setup.status === "waiting"} />
        ) : !issue && !error && <p role="status">正在准备百应扫码页面…</p>}
        <Problem text={error || issue} />
      </div>
      <footer>
        <button type="button" autoFocus onClick={() => close(true)}>稍后授权</button>
        {(error || (issue && setup?.supported)) && <button type="button" className="primary" onClick={retry}>重试</button>}
      </footer>
    </dialog>
  );
}
