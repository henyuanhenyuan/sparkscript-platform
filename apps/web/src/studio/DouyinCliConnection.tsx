import { useEffect, useRef, useState } from "react";
import { QrCode, RefreshCw } from "lucide-react";
import { api } from "../core/api";
import { errorText, Problem } from "./shared";
import "./douyinCliConnection.css";

type LoginState = {
  installed: boolean;
  loggedIn: boolean;
  accountLabel?: string;
  loginStatus: "idle" | "pending" | "expired" | "success";
  loginBusy?: boolean;
  flowId?: string;
  expiresAt?: string;
  qrDataUrl?: string;
  retryAfterSeconds?: number;
};
const endpoint = "/api/douyin/cli";

export function DouyinCliConnection() {
  const [state, setState] = useState<LoginState>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [paused, setPaused] = useState(false);
  const [now, setNow] = useState(Date.now);
  const generation = useRef(0);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    const epoch = generation.current;
    void api.get<LoginState>(endpoint + "/status", controller.signal).then(
      (next) => { if (!controller.signal.aborted && generation.current === epoch) setState(next); },
      (failure: unknown) => { if (!controller.signal.aborted && generation.current === epoch) setError(errorText(failure)); },
    );
    return () => { mounted.current = false; controller.abort(); generation.current++; };
  }, []);

  const flowId = state?.flowId;
  const expiresAt = state?.expiresAt;
  const retryAfter = state?.retryAfterSeconds;
  const pending = state?.loginStatus === "pending";

  useEffect(() => {
    if (!pending) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [pending, flowId]);

  useEffect(() => {
    if (!pending || !flowId || !expiresAt || busy || paused) return;
    let stopped = false;
    let timer: number;
    const epoch = generation.current;
    const delay = Math.max(2, Math.min(30, retryAfter || 2)) * 1000;
    async function check() {
      if (stopped || Date.now() >= Date.parse(expiresAt!)) return;
      try {
        const next = await api.post<LoginState>(endpoint + "/login/complete", { flowId });
        if (stopped || generation.current !== epoch) return;
        setState(next);
        setError("");
        if (next.loginStatus === "pending" && next.flowId === flowId) {
          timer = window.setTimeout(check, Math.max(2, Math.min(30, next.retryAfterSeconds || 2)) * 1000);
        }
      } catch (failure) {
        if (stopped || generation.current !== epoch) return;
        // Another tab may have finished this login; read its current state.
        try {
          const next = await api.get<LoginState>(endpoint + "/status");
          if (stopped || generation.current !== epoch) return;
          setState(next);
          if (next.loginStatus !== "pending" || next.flowId !== flowId) {
            setError("");
            return;
          }
        } catch { /* Keep the original error and the manual retry control. */ }
        if (!stopped && generation.current === epoch) {
          setError(errorText(failure));
          setPaused(true);
        }
      }
    }
    timer = window.setTimeout(check, delay);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [pending, flowId, expiresAt, retryAfter, busy, paused]);

  async function act(start: boolean) {
    if (busy) return;
    const epoch = ++generation.current;
    setBusy(true);
    setError("");
    setPaused(false);
    try {
      const next = start
        ? await api.post<LoginState>(endpoint + "/login", { force: Boolean(state?.loggedIn || state?.flowId) })
        : await api.get<LoginState>(endpoint + "/status");
      if (mounted.current && generation.current === epoch) { setState(next); setNow(Date.now()); }
    } catch (failure) {
      if (mounted.current && generation.current === epoch) setError(errorText(failure));
    } finally {
      if (mounted.current && generation.current === epoch) setBusy(false);
    }
  }

  const remaining = expiresAt ? Math.max(0, Math.ceil((Date.parse(expiresAt) - now) / 1000)) : 0;
  const expired = state?.loginStatus === "expired" || Boolean(pending && remaining <= 0);
  const showQr = pending && !expired && Boolean(state?.qrDataUrl);
  const label = state?.loginBusy ? "其他管理员正在登录" : showQr ? "等待扫码" : expired ? "二维码已过期" : state?.loggedIn ? "已登录" : state ? "未登录" : "正在读取";

  return (
    <section className="sheet glass douyin-cli-connection" aria-label="抖音账号">
      <div className="section-head">
        <h2>抖音账号</h2>
        <span className="pill" role="status" aria-live="polite">{label}</span>
      </div>
      <p>连接工作台共用的抖音账号，用于查询作品、收藏和作品文本。</p>
      {state?.accountLabel && <p className="hint">当前账号：{state.accountLabel}</p>}
      {state?.installed === false && <p className="hint">服务器尚未配置抖音登录工具，请联系管理员。</p>}
      {showQr && (
        <div className="douyin-cli-scan">
          <img src={state!.qrDataUrl} alt="抖音账号登录二维码" width={280} height={280} />
          <div className="douyin-cli-scan-copy">
            <h3>使用抖音扫一扫</h3>
            <p>打开抖音扫描二维码，在手机上确认授权。登录结果会自动更新。</p>
            <p className="hint">二维码剩余 {Math.floor(remaining / 60)} 分 {remaining % 60} 秒</p>
            {state?.loggedIn && <p className="hint">确认后，工作台将使用本次授权的账号。</p>}
          </div>
        </div>
      )}
      {expired && <p className="hint" role="status">本次二维码已过期，请重新生成后扫码。</p>}
      {state?.loginStatus === "success" && <p className="success" role="status">抖音账号已连接。</p>}
      <Problem text={error} />
      <div className="actions">
        <button className="primary" disabled={busy || !state?.installed || state.loginBusy} onClick={() => void act(true)}>
          <QrCode size={16} aria-hidden="true" />
          {busy ? "正在处理…" : state?.flowId ? "重新生成二维码" : state?.loggedIn ? "重新扫码登录" : "扫码登录"}
        </button>
        <button disabled={busy} onClick={() => void act(false)}>
          <RefreshCw size={15} aria-hidden="true" />{paused ? "继续检查登录" : "刷新状态"}
        </button>
      </div>
      <p className="hint">扫码前请阅读<a href="https://lf3-cdn-tos.draftstatic.com/obj/ies-hotsoon-draft/microapp/86028a46-aa98-44d8-96eb-7b6add11cbe9.html" target="_blank" rel="noopener noreferrer"> CLI 使用说明</a>。</p>
    </section>
  );
}
