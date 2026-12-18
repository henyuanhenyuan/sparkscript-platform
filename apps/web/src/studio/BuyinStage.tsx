import { useEffect, useRef, useState } from "react";
import { Link } from "../core/router";
import { api } from "../core/api";
import { researchPath, type Research } from "./researchApi";
import { Problem, Source, useAction, useLoad, errorText } from "./shared";
import { type Save } from "./SourceVideos";
import { BuyinBoardActions } from "./BuyinBoardActions";
import { BuyinRemoteWindow } from "./BuyinRemoteWindow";
import { BuyinRankings } from "./BuyinRankTables";
import {
  rankingPeriod,
  rankingsProgress,
  type RankingMetric,
} from "./buyinRankings";
import type { BuyinAvailability } from "./buyinHandoff";
import {
  BUYIN_AUTHORIZED,
  bindingLabel,
  loginLabel,
  retentionLabel,
  promotionPage,
  requestBuyinAuthorization,
  windowActive,
  type BuyinSetup as Setup,
  type BuyinSource as Capability,
} from "./buyinAuthorization";
const setupPath = "/api/buyin/setup";

function remoteAvailability(
  source: Capability | undefined,
  setup: Setup | undefined,
): BuyinAvailability {
  if (source?.ready) return "ready";
  if (
    setup?.pageIssue === "permission" ||
    setup?.pageIssue === "rate_limit" ||
    setup?.pageIssue === "network"
  ) {
    return setup.pageIssue;
  }
  if (setup?.status === "checking" || setup?.readPending) {
    return "remoteReading";
  }
  if (
    setup?.status === "waiting" &&
    (!setup.loginVerified || setup.loginExpired)
  ) {
    return "remoteScan";
  }
  if (
    setup?.savedLoginAvailable ||
    (setup?.status === "waiting" && setup.loginVerified && !setup.loginExpired)
  ) {
    return "remoteReady";
  }
  return "remoteLegacy";
}

function ProductIdentity({ name, id }: { name: string; id?: string | null }) {
  const [copied, setCopied] = useState("");
  async function copy(label: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(label + "已复制。");
    } catch {
      setCopied("可直接选中" + label + "后复制。");
    }
  }
  return (
    <div className="buyin-identity">
      <div>
        <small>本期商品名称</small>
        <strong>{name || "尚未提供名称"}</strong>
        {name && (
          <button type="button" onClick={() => copy("商品名称", name)}>
            复制名称
          </button>
        )}
      </div>
      <div>
        <small>本期商品编号</small>
        <strong className="copyable-id">
          {id || "尚未取得可核实的商品编号"}
        </strong>
        {id && (
          <button type="button" onClick={() => copy("商品编号", id)}>
            复制编号
          </button>
        )}
      </div>
      {copied && <small role="status">{copied}</small>}
    </div>
  );
}

function BindBuyin({
  task,
  refresh,
  ready,
  onSetup,
  savedLogin,
  snapshot,
  refreshKey,
}: {
  task: Research;
  refresh: () => void;
  ready: boolean;
  onSetup: (snapshot: Setup | undefined) => void;
  savedLogin: boolean;
  snapshot: boolean;
  refreshKey: number;
}) {
  const read = (signal?: AbortSignal) =>
    api.get<Setup>(setupPath + "?taskId=" + encodeURIComponent(task.id), signal);
  const flowRevision = task.flow?.stage === "buyin" ? task.revision : undefined;
  const state = useLoad(JSON.stringify([task.id, task.productUrl]), read, true);
  const lastReloadSignal = useRef<string>("");
  useEffect(() => {
    const token = JSON.stringify([refreshKey, flowRevision]);
    if (!lastReloadSignal.current) {
      lastReloadSignal.current = token;
      return;
    }
    if (lastReloadSignal.current !== token) {
      lastReloadSignal.current = token;
      state.reload();
    }
  }, [refreshKey, flowRevision, state.reload]);
  const action = useAction();
  const [pollError, setPollError] = useState("");
  const [copyStatus, setCopyStatus] = useState("");
  const [manualRun, setManualRun] = useState<string>();
  const binding = state.data;
  const status = binding?.status;
  const active = windowActive(binding);
  const watching = active;
  const productPage = promotionPage(binding);
  const pageIssue = binding?.pageIssue;
  const restricted = pageIssue === "permission" || pageIssue === "rate_limit";
  const copyPage = Boolean(
    productPage && !binding?.remoteBrowser && (binding?.legacyWindow || binding?.canOpenProduct !== true),
  );
  async function copyProductPage() {
    if (!productPage) return;
    try {
      await navigator.clipboard.writeText(productPage);
      setCopyStatus("已复制，可粘贴到原百应窗口的地址栏。");
    } catch {
      setCopyStatus("请选中下方商品详情地址，复制到原百应窗口的地址栏。");
    }
  }
  useEffect(() => {
    onSetup(binding);
  }, [binding, onSetup]);
  useEffect(() => {
    if (!watching || action.pending) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (document.visibilityState === "hidden") {
        if (live) timer = setTimeout(poll, 4000);
        return;
      }
      try {
        const next = await read();
        if (!live) return;
        state.setData(next);
        setPollError("");
      } catch (error) {
        if (live) setPollError(errorText(error));
      }
      if (live) timer = setTimeout(poll, 2500);
    };
    timer = setTimeout(poll, 2500);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [task.id, task.productUrl, watching, action.pending]);
  const previousStatus = useRef<Setup["status"] | undefined>(undefined);
  useEffect(() => {
    if (previousStatus.current !== undefined && previousStatus.current !== "ready" && status === "ready") {
      refresh();
    }
    previousStatus.current = status;
  }, [status, refresh]);
  useEffect(() => {
    if (binding?.loginExpired) refresh();
  }, [binding?.loginExpired, refresh]);
  const wasSaved = useRef<boolean | undefined>(undefined);
  useEffect(() => {
    if (binding?.savedLoginAvailable == null) return;
    if (
      wasSaved.current === false &&
      binding.savedLoginAvailable &&
      status !== "ready"
    )
      refresh();
    wasSaved.current = binding.savedLoginAvailable;
  }, [binding?.savedLoginAvailable, refresh, status]);
  function send(
    command: "start" | "confirm" | "cancel" | "retry" | "open-product" | "reauthorize",
  ) {
    return action.run(async () => {
      if (command === "reauthorize" && binding?.runId) {
        await api.post(setupPath + "/cancel", { taskId: task.id, runId: binding.runId });
      }
      const gmv = Boolean(binding?.remoteBrowser && binding.automaticRead
        && (command === "confirm" || command === "reauthorize"));
      const endpoint = gmv ? "read" : command === "reauthorize" ? "start" : command;
      const next = await api.post<Setup>(setupPath + "/" + endpoint, {
        taskId: task.id,
        ...(command === "start" || command === "reauthorize" ? {} : { runId: binding?.runId }),
        ...(gmv ? { rankingMetric: "gmv" } : {}),
      });
      setPollError("");
      state.setData(next);
    });
  }
  if (binding?.remoteBrowser) {
    const manual = binding.automaticRead && status === "waiting" && !binding.readPending &&
      binding.loginVerified && !binding.loginExpired && !pageIssue && binding.runId;
    return (
      <div className="buyin-binding">
        {!ready && (
          <button type="button" onClick={requestBuyinAuthorization}>扫码授权百应</button>
        )}
        {manual && (
          <>
            <button type="button" aria-expanded={manualRun === manual}
              onClick={() => setManualRun(manualRun === manual ? undefined : manual)}>
              核对百应官方页面
            </button>
            {manualRun === manual && (
              <>
                <p className="hint">在百应打开本商品近30天的逐视频成交金额榜，再点击下方按钮。</p>
                <BuyinRemoteWindow key={manual} taskId={task.id} runId={manual}
                  productId={binding.productId || undefined} canOperate={!action.pending} />
                <button type="button" disabled={action.pending} onClick={() => send("confirm")}>读取当前 GMV 榜</button>
              </>
            )}
          </>
        )}
        <Problem text={action.error || state.error || pollError} retry={state.reload} />
      </div>
    );
  }
  return (
    <div className="buyin-binding">
      <>
        <div className="actions">
          {binding && !active && !snapshot && (
            <button
              className={ready ? undefined : "primary"}
              disabled={!binding?.desktopAvailable || action.pending}
              onClick={() => send("start")}
            >
              {ready || status === "ready"
                ? "重新核对本商品榜单"
                : binding?.existingBrowserOnly
                  ? "连接当前已登录的百应窗口"
                : binding?.reusableSession
                  ? "在原百应窗口核对本商品"
                : savedLogin || binding?.savedLoginAvailable
                  ? "复用百应登录核对本商品"
                  : "打开百应并保存登录"}
            </button>
          )}
          {active && (
            <>
              {binding?.loginExpired && (
                <button className="primary" disabled={action.pending} onClick={() => send("reauthorize")}>
                  {binding?.existingWindow ? "重新检查原窗口状态" : "重新验证百应登录"}
                </button>
              )}
              {productPage &&
                !restricted &&
                !binding?.loginExpired &&
                (copyPage ? (
                  <button className="primary" onClick={copyProductPage}>
                    复制本商品百应详情地址
                  </button>
                ) : (
                  <button
                    className="primary"
                    disabled={action.pending || status !== "waiting"}
                    onClick={() => send("open-product")}
                  >
                    在原百应窗口打开本商品
                  </button>
                ))}
              {pageIssue === "network" &&
                binding?.canRetryPage &&
                status === "waiting" &&
                !binding.legacyWindow && (
                  <button
                    disabled={action.pending}
                    onClick={() => send("retry")}
                  >
                    在原窗口重试百应页面
                  </button>
                )}
              <button
                className={productPage ? undefined : "primary"}
                disabled={
                  action.pending || binding?.loginExpired || binding?.readPending || (status === "waiting" &&
                    restricted)
                }
                onClick={() =>
                  status === "waiting" ? send("confirm") : state.reload()
                }
              >
                {status === "waiting"
                  ? "核对原窗口中的商品榜单"
                  : "刷新核对状态"}
              </button>
              <button disabled={action.pending} onClick={() => send("cancel")}>
                取消绑定
              </button>
            </>
          )}
        </div>
        {active && copyPage && !restricted && (
          <div className="hint">
            <p>将本商品百应详情地址粘贴到已登录的原窗口地址栏，按回车打开。</p>
            <code className="copyable-id">{productPage}</code>
            {copyStatus && <p role="status">{copyStatus}</p>}
          </div>
        )}
        {active && pageIssue && (
          <p className="source-warning" role="status">
            {pageIssue === "network"
              ? binding?.legacyWindow
                ? "百应页面遇到网络错误。请在原窗口手动刷新一次，等页面恢复后再核对。"
                : binding?.canRetryPage
                  ? "百应页面遇到网络错误，可在原窗口重试本页。"
                  : "百应页面遇到网络错误。等官方页面恢复，或导入已获授权的结算金额榜或成交 GMV 榜。"
              : pageIssue === "rate_limit"
                ? "百应已限制当前请求。按官方提示等待，或导入授权报告。"
                : "当前百应身份没有访问该页面的权限。请核对账号角色或导入授权报告。"}
          </p>
        )}
        {!active && !snapshot && binding?.desktopAvailable && (
          <p className="hint">
            {binding.existingBrowserOnly
              ? "连接你当前已登录的百应窗口即可，切换商品继续使用这扇窗口。"
              : "本机核验官方登录后，会为当前管理员留存专用会话。随后可在同一窗口核对本商品榜单。"}
          </p>
          )}
          {active && !productPage && (
            <p className="hint">
              找不到本商品推广页时，请在“编辑商品”中填写商品编号，或粘贴百应商品决策页地址/推广编号，保存后重新连接本商品。
            </p>
          )}
          {active && (
          <ol className="buyin-instructions">
            <li>
              {binding?.existingWindow
                ? "继续使用你当前已登录的百应窗口，工作台在这扇窗口中核对商品榜单。"
                : binding?.legacyWindow
                ? "继续使用已打开的百应官方窗口。如果已经进入工作台，直接查找本期商品。此窗口核对榜单成功后会一并留存登录状态。"
                : binding?.loginVerified
                  ? "保持已核验登录的百应官方窗口打开。"
                  : savedLogin || binding?.savedLoginAvailable
                    ? "在本机原百应窗口继续操作。若已进入官方工作台，可直接查找商品。"
                    : "查看本机打开的百应窗口。如果停在官方登录页，按账号身份登录。已经进入工作台时，直接查找商品。"}
            </li>
            <li>
              {productPage
                ? "在原百应窗口打开本商品推广详情。"
                : "在达人工作台可从“选品 → 选品广场”按上方编号或名称查找商品。"}
              在商品详情中点击“带货内容”，选择“视频”和“近30天”，按结算金额降序查看。顶部“带货数据”展示商品汇总。若账号另有逐视频成交明细，可打开精确成交 GMV 榜或导入获授权的报告。
            </li>
            <li>
              若已在目标榜单，保持该页面打开，回到这里点击“核对原窗口中的商品榜单”。
              <Source url={task.productUrl}>查看本期商品详情</Source>
            </li>
          </ol>
        )}
        {!active && binding && !binding.desktopAvailable && (
          <p className="hint">
            {binding.message}
          </p>
        )}
      </>
      {binding?.message && status !== "idle" && (
        <p
          className={status === "error" ? "source-warning" : "hint"}
          role="status"
        >
          {binding.message}
        </p>
      )}
      <Problem
        text={action.error || pollError || state.error}
        retry={state.reload}
      />
    </div>
  );
}

export function BuyinStage({
  task,
  admin,
  write,
  busy,
  save,
  collect,
  sourceState,
  sourceRestored,
  refreshTask,
}: {
  task: Research;
  admin: boolean;
  write: boolean;
  busy: boolean;
  save: Save;
  collect: (metric: RankingMetric) => void;
  sourceState: (status: BuyinAvailability) => void;
  sourceRestored?: () => void;
  refreshTask?: () => void;
}) {
  const capability = useLoad(
    JSON.stringify([task.id, task.productUrl]),
    () => api.get<Capability>(researchPath(task.id) + "/buyin-source"),
    true,
  );
  const refresh = capability.reload;
  useEffect(() => {
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refresh]);
  const ready = capability.data?.ready === true;
  const pendingSnapshot =
    capability.data?.mode === "snapshot" ? capability.data : null;
  const savedSnapshot = task.sourceReports?.buyin?.snapshot;
  const processedSnapshot = useRef(savedSnapshot?.id);
  useEffect(() => {
    if (savedSnapshot?.id && processedSnapshot.current !== savedSnapshot.id)
      refresh();
    processedSnapshot.current = savedSnapshot?.id;
  }, [savedSnapshot?.id, refresh]);
  const [setup, setSetup] = useState<Setup>();
  const [setupRefresh, setSetupRefresh] = useState(0);
  const readAction = useAction();
  useEffect(() => {
    function authorized() {
      setSetupRefresh((version) => version + 1);
      refresh();
    }
    window.addEventListener(BUYIN_AUTHORIZED, authorized);
    return () => window.removeEventListener(BUYIN_AUTHORIZED, authorized);
  }, [refresh]);
  function prepareRead(metric: RankingMetric) {
    return readAction.run(async () => {
      try {
        const next = await api.post<Setup>(setupPath + "/read", {
          taskId: task.id,
          ...(setup?.remoteBrowser || metric === "gmv" ? { rankingMetric: metric } : {}),
          ...(setup?.remoteBrowser ? { runId: setup.runId } : {}),
        });
        setSetup(next);
      } finally {
        setSetupRefresh((version) => version + 1);
        refresh();
        refreshTask?.();
      }
    });
  }
  const browserSource = !["http", "disabled"].includes(capability.data?.mode ?? "");
  const currentSetup =
    admin && browserSource && (!setup?.taskId || setup.taskId === task.id)
      ? setup
      : undefined;
  const opened = windowActive(currentSetup);
  const remote = currentSetup?.remoteBrowser === true;
  const remoteStatus = remote ? remoteAvailability(capability.data, currentSetup) : undefined;
  const waitingForScan = remoteStatus === "remoteScan";
  const backgroundNeedsInput = waitingForScan;
  const promptedRun = useRef<string | null>(null);
  useEffect(() => {
    if (!waitingForScan || !currentSetup?.runId || promptedRun.current === currentSetup.runId) return;
    promptedRun.current = currentSetup.runId;
    requestBuyinAuthorization();
  }, [waitingForScan, currentSetup?.runId]);
  const prevReadBusy = useRef(false);
  useEffect(() => {
    const busyNow = Boolean(
      (remote || currentSetup?.automaticRead) &&
        (currentSetup?.status === "checking" || currentSetup?.readPending),
    );
    if (prevReadBusy.current && !busyNow && currentSetup?.status === "ready") {
      refreshTask?.();
    }
    prevReadBusy.current = busyNow;
  }, [remote, currentSetup?.automaticRead, currentSetup?.status, currentSetup?.readPending, refreshTask]);
  const browserRead = Boolean(currentSetup?.remoteBrowser && (currentSetup.canResumeRead || currentSetup.status === "waiting"
    && currentSetup.loginVerified && !currentSetup.loginExpired && !currentSetup.pageIssue));
  const lastReady = useRef<boolean | undefined>(undefined);
  const setupKnown = Boolean(currentSetup);
  const reportChange = useRef(sourceRestored);
  reportChange.current = sourceRestored;
  useEffect(() => {
    const verified = capability.data?.ready;
    const mode = capability.data?.mode;
    const status: BuyinAvailability = remoteStatus ?? (verified
      ? "ready"
      : opened && currentSetup?.pageIssue
        ? currentSetup.pageIssue
        : mode === "snapshot"
          ? "snapshotIncomplete"
          : opened && (currentSetup?.savedLoginAvailable === true || currentSetup?.existingWindow && currentSetup.loginVerified)
            ? "savedWindow"
            : opened &&
                currentSetup?.loginVerified &&
                currentSetup.savedLoginAvailable === false
              ? "verifiedWindow"
              : opened
                ? "windowOpen"
                : capability.data?.authenticated || capability.data?.savedLoginAvailable ||
                    currentSetup?.savedLoginAvailable || currentSetup?.existingWindow && currentSetup.loginVerified
                  ? "savedLogin"
                  : mode === "disabled" ||
                      mode === "unconfigured" ||
                      mode === "unavailable"
                    ? mode
                    : capability.error || verified === false
                      ? "unknown"
                      : "checking");
    sourceState(status);
    if (verified == null || (admin && browserSource && !setupKnown)) return;
    const previous = lastReady.current;
    lastReady.current = verified;
    if (previous === false && verified && !remote && !currentSetup?.automaticRead) reportChange.current?.();
  }, [
    capability.data,
    capability.error,
    sourceState,
    opened,
    currentSetup?.savedLoginAvailable,
    currentSetup?.loginVerified,
    currentSetup?.pageIssue,
    currentSetup?.existingWindow,
    currentSetup?.automaticRead,
    setupKnown,
    admin,
    browserSource,
    remote,
    remoteStatus,
  ]);
  const accessControls = (
    <>
      <div className="buyin-sources">
        {!opened && !remote && (
          <Source url="https://buyin.jinritemai.com/mpa/account/roles-select">
            打开巨量百应
          </Source>
        )}
        {admin && <Link to="/settings/integrations/http">管理数据源</Link>}
      </div>
      <dl className="buyin-statuses">
        {!remote && capability.data?.mode !== "http" && (
          <>
            <div>
              <dt>官方窗口登录</dt>
              <dd>{loginLabel(capability.data, currentSetup)}</dd>
            </div>
            <div>
              <dt>登录态留存</dt>
              <dd>{retentionLabel(capability.data, currentSetup)}</dd>
            </div>
          </>
        )}
        {!remote && (
          <div>
            <dt>当前商品榜单</dt>
            <dd>{bindingLabel(capability.data, currentSetup)}</dd>
          </div>
        )}
        <div>
          <dt>已读取视频</dt>
          <dd>{rankingsProgress(task)}</dd>
        </div>
      </dl>
      {pendingSnapshot && rankingPeriod(pendingSnapshot) && (
        <p className="hint">
          待读取的榜单快照 · 统计期 {rankingPeriod(pendingSnapshot)}
          {pendingSnapshot.observedAt &&
            " · 核对时间 " + pendingSnapshot.observedAt}
        </p>
      )}
      {savedSnapshot && (
        <p className="hint">
          已读取的榜单快照{" "}
          {rankingPeriod(savedSnapshot) &&
            " · 统计期 " + rankingPeriod(savedSnapshot)}{" "}
          · 核对时间 {savedSnapshot.observedAt}
        </p>
      )}
      {!remote && (!opened ||
        ready ||
        capability.data?.bindingScope === "otherProduct") && (
        <p className="hint" role="status">
          {capability.data?.reason ||
            (capability.error
              ? "暂时无法核验自动读取能力。"
              : "正在检查本商品的百应数据源…")}
        </p>
      )}
      <Problem text={capability.error} retry={refresh} />
      {admin && browserSource && (
        <BindBuyin
          task={task}
          ready={ready}
          refresh={refresh}
          onSetup={setSetup}
          savedLogin={
            !pendingSnapshot && (capability.data?.authenticated === true ||
              capability.data?.savedLoginAvailable === true)
          }
          snapshot={Boolean(pendingSnapshot)}
          refreshKey={setupRefresh}
        />
      )}
      <Problem text={readAction.error} />
    </>
  );
  const hasRows = Boolean(task.buyin.length || task.settlement?.length);
  return (
    <>
      <ProductIdentity
        name={task.productName}
        id={currentSetup?.productId || capability.data?.productId}
      />
      {hasRows ? (
        <details className="disclosure">
          <summary>查看百应自动采集与授权</summary>
          {accessControls}
        </details>
      ) : accessControls}
      <BuyinRankings
        task={task}
        initialMetric={capability.data?.rankingMetric}
        actions={(metric) => (
          <BuyinBoardActions
            key={metric}
            task={task}
            metric={metric}
            sourceRevision={JSON.stringify([
              capability.data?.ready,
              capability.data?.mode,
              currentSetup?.status,
              currentSetup?.reportBound,
              currentSetup?.loginExpired,
              savedSnapshot?.id,
            ])}
            save={save}
            busy={busy || readAction.pending || Boolean(!backgroundNeedsInput && currentSetup?.readPending)
              || currentSetup?.status === "opening" || currentSetup?.status === "checking"}
            write={write}
            collect={collect}
            prepare={(browserRead && !backgroundNeedsInput) || (metric === "settlement" && admin && currentSetup?.existingBrowserOnly && currentSetup.desktopAvailable)
              ? () => prepareRead(metric) : undefined}
          />
        )}
      />
    </>
  );
}
