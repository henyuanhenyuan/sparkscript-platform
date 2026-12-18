import { Component, lazy, Suspense, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  ArrowLeft,
  ArrowRight,
  BookMarked,
  ChevronRight,
  Clapperboard,
  FileText,
  Layers3,
  LogOut,
  Menu,
  PanelsTopLeft,
  Plug,
  ScanLine,
  ShieldCheck,
  SlidersHorizontal,
  UsersRound,
  X,
} from "lucide-react";
import {
  api,
  getProductTask,
  getProductTasks,
  getSession,
  getUsers,
  login,
  logout,
  setUnauthorizedHandler,
} from "../core/api";
import { Link, matchPath, Redirect, useRouter } from "../core/router";
import type { Session } from "../core/types";
import { assets, type Library } from "./libraryData";
import type { DashboardData } from "./Dashboard";
import { research } from "./researchApi";
import { roleLabel, roleOf } from "./roles";
import { IntegrationPage } from "./IntegrationPage";
import { BuyinAuthorizationPrompt, setBuyinAuthorizationDeferred } from "./BuyinAuthorizationPrompt";
import {
  can,
  Empty,
  Field,
  fmtDate,
  Header,
  Loading,
  Problem,
  Source,
  useAction,
  useLoad,
  usePageRead,
  value,
} from "./shared";

const Dashboard = lazy(() => import("./Dashboard").then(({ Dashboard }) => ({ default: Dashboard })));
const ResearchHome = lazy(() => import("./ResearchHome").then(({ ResearchHome }) => ({ default: ResearchHome })));
const ResearchDetail = lazy(() => import("./Research").then(({ ResearchDetail }) => ({ default: ResearchDetail })));
const LibraryPage = lazy(() => import("./Libraries").then(({ LibraryPage }) => ({ default: LibraryPage })));
const ScriptPage = lazy(() => import("./ScriptDetail").then(({ ScriptPage }) => ({ default: ScriptPage })));
const EditScriptPage = lazy(() => import("./ScriptEditor").then(({ EditScriptPage }) => ({ default: EditScriptPage })));
const NewScriptPage = lazy(() => import("./ScriptEditor").then(({ NewScriptPage }) => ({ default: NewScriptPage })));
const AccountSettings = lazy(() => import("./accounts").then(({ AccountSettings }) => ({ default: AccountSettings })));

class RouteBoundary extends Component<{ children: ReactNode }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed
      ? <Problem text="页面暂时无法显示。" retry={() => window.location.reload()} />
      : this.props.children;
  }
}

const navGroups = [
  {
    name: "工作台",
    items: [
      {
        path: "/",
        label: "研究总览",
        icon: PanelsTopLeft,
        perms: ["task.read"],
      },
      {
        path: "/research",
        label: "商品研究",
        icon: ScanLine,
        perms: ["task.read"],
      },
    ],
  },
  {
    name: "知识库",
    items: [
      {
        path: "/knowledge/scripts",
        label: "脚本库",
        icon: FileText,
        perms: ["script.read"],
      },
      {
        path: "/knowledge/creators",
        label: "达人库",
        icon: UsersRound,
        perms: ["creator.read"],
      },
      {
        path: "/knowledge/memory",
        label: "团队记忆",
        icon: BookMarked,
        perms: ["memory.read"],
      },
      {
        path: "/knowledge/hooks",
        label: "爆款开头库",
        icon: Clapperboard,
        perms: ["hook.read"],
      },
    ],
  },
  {
    name: "设置",
    items: [
      {
        path: "/settings/integrations",
        label: "接口",
        icon: Plug,
        perms: ["mcp.manage", "skill.read", "skill.manage", "user.manage"],
      },
      {
        path: "/settings/memory",
        label: "记忆设置",
        icon: SlidersHorizontal,
        perms: ["memory.read"],
      },
      {
        path: "/settings/accounts",
        label: "账号管理",
        icon: ShieldCheck,
        perms: ["user.manage"],
      },
    ],
  },
];
const flatNav = navGroups.flatMap((g) => g.items);
const itemFor = (path: string) =>
  flatNav.find(
    (i) => i.path !== "/" && (path === i.path || path.startsWith(i.path + "/")),
  ) ||
  (path === "/"
    ? flatNav[0]
    : /^\/tasks(\/|$)/.test(path)
      ? flatNav[1]
      : undefined);
function Brand() {
  return (
    <span className="brand">
      <span className="brand-symbol">
        <Layers3 size={23} strokeWidth={2} />
      </span>
      达人研究台
    </span>
  );
}
function Login({ onLogin }: { onLogin: (s: Session) => void }) {
  const action = useAction();
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    await action.run(async () =>
      onLogin(await login(value(f, "email"), String(f.get("password") || ""))),
    );
  }
  return (
    <main className="login-layout">
      <div className="login-glass">
        <section className="login-art">
          <Brand />
          <div className="film-stack" aria-hidden="true">
            <div className="film sheet-three" />
            <div className="film sheet-two" />
            <div className="film sheet-one">
              <ScanLine size={64} />
              <span />
              <span />
            </div>
          </div>
          <div className="login-copy">
            <h2>商品视频研究台</h2>
            <p>采样、拆解、筛选与脚本创作</p>
          </div>
        </section>
        <form className="login-form" onSubmit={submit}>
          <div>
            <h1>登录工作台</h1>
            <p>使用你的团队账号继续。</p>
          </div>
          <Field label="邮箱">
            <input
              name="email"
              type="email"
              required
              autoComplete="username"
              placeholder="工作邮箱"
            />
          </Field>
          <Field label="密码">
            <input
              name="password"
              type="password"
              required
              autoComplete="current-password"
              placeholder="输入账号密码"
            />
          </Field>
          <Problem text={action.error} />
          <button className="primary" disabled={action.pending}>
            {action.pending ? "正在登录…" : "登录"}
            <ArrowRight size={16} />
          </button>
        </form>
      </div>
    </main>
  );
}
function Historical({ id }: { id?: string }) {
  const list = useLoad("historical:" + id, async () =>
    id
      ? { detail: (await getProductTask(id)).task, tasks: [] }
      : { tasks: (await getProductTasks()).tasks, detail: null },
  );
  if (!list.data)
    return list.error ? (
      <Problem text={list.error} retry={list.reload} />
    ) : (
      <Loading />
    );
  const { detail, tasks } = list.data;
  return (
    <>
      <Link className="back" to={id ? "/tasks" : "/research"}>
        <ArrowLeft size={15} />
        {id ? "历史任务" : "商品研究"}
      </Link>
      <Header
        title={detail?.productName || "历史任务"}
        detail={
          detail
            ? "原任务资料与已生成的脚本。"
            : "查看旧流程中保存的商品资料与产出。"
        }
      />
      <section className="glass sheet">
        {detail ? (
          <>
            <Source url={detail.productUrl}>商品链接</Source>
            <p className="verbatim">
              {detail.facts?.summary || detail.brief || detail.specification}
            </p>
            <h3>已保存对标</h3>
            {detail.benchmarks.length ? (
              detail.benchmarks.map((b) => (
                <p key={b.id}>
                  <Source url={b.url}>{b.title}</Source>
                  {b.reason && <small>{b.reason}</small>}
                </p>
              ))
            ) : (
              <p>暂无对标</p>
            )}
            <h3>关联脚本</h3>
            {detail.scriptIds.length ? (
              detail.scriptIds.map((s, i) => (
                <p key={s}>
                  <Link to={"/knowledge/scripts/" + encodeURIComponent(s)}>
                    脚本 {i + 1}
                  </Link>
                </p>
              ))
            ) : (
              <p>暂无脚本</p>
            )}
          </>
        ) : tasks.length ? (
          tasks.map((t) => (
            <Link
              key={t.id}
              className="script-link"
              to={"/tasks/" + encodeURIComponent(t.id)}
            >
              <span className="grow">
                <strong>{t.productName}</strong>
                <small>{t.specification}</small>
              </span>
              {fmtDate(t.updatedAt)}
              <ChevronRight size={15} />
            </Link>
          ))
        ) : (
          <Empty title="暂无历史任务" />
        )}
      </section>
    </>
  );
}
// Keep the route reads outside the Suspense boundaries for their page modules.
function DashboardRoute({ session }: { session: Session }) {
  const [days, setDays] = useState(30);
  const result = usePageRead("dashboard", (signal) =>
    api.get<DashboardData>("/api/research-dashboard?days=" + days, signal),
    true,
  );
  return (
    <Suspense fallback={<Loading />}>
      <Dashboard
        session={session}
        days={days}
        result={result}
        onChangePeriod={(next) => {
          setDays(next);
          result.reload();
        }}
      />
    </Suspense>
  );
}

function ResearchHomeRoute({ session }: { session: Session }) {
  const list = usePageRead("research-list", research.list, true);
  return (
    <Suspense fallback={<Loading />}>
      <ResearchHome session={session} list={list} />
      {roleOf(session.roles) !== "employee" && (
        <Link className="history-link" to="/tasks">
          查看历史任务
          <ArrowRight size={14} />
        </Link>
      )}
    </Suspense>
  );
}

function ResearchDetailRoute({ id, session }: { id: string; session: Session }) {
  const data = usePageRead(id, signal => research.get(id, signal), true);
  return (
    <Suspense fallback={<Loading />}>
      <ResearchDetail id={id} session={session} data={data} />
    </Suspense>
  );
}

function LibraryRoute({ tab, session, settings }: { tab: Library; session: Session; settings?: boolean }) {
  const [archived, setArchived] = useState(false);
  const result = useLoad(tab + archived, (signal) => assets(tab, archived, signal));
  return (
    <Suspense fallback={<Loading />}>
      <LibraryPage
        tab={tab}
        session={session}
        settings={settings}
        archived={archived}
        onArchiveChange={setArchived}
        result={result}
      />
    </Suspense>
  );
}

function AccountsRoute({ session }: { session: Session }) {
  const result = useLoad("accounts", getUsers);
  return (
    <Suspense fallback={<Loading />}>
      <AccountSettings session={session} result={result} />
    </Suspense>
  );
}

function Route({ session }: { session: Session }) {
  const { path } = useRouter(),
    item = itemFor(path),
    allowed = flatNav.filter((i) => can(session, ...i.perms));
  if (path === "/login") return <Redirect to={allowed[0]?.path || "/"} />;
  const legacyTab = /^\/settings\/(mcp|skills|model)$/.exec(path)?.[1];
  if (legacyTab) return <Redirect to={"/settings/integrations/" + legacyTab} />;
  if (path === "/settings/interfaces")
    return <Redirect to="/settings/integrations" />;
  if (path === "/settings" || path === "/knowledge") {
    const base = path.startsWith("/settings") ? "/settings/" : "/knowledge/";
    const first = allowed.find((i) => i.path.startsWith(base));
    if (first) return <Redirect to={first.path} />;
  }
  if (path === "/" && item && !can(session, ...item.perms) && allowed.length)
    return <Redirect to={allowed[0].path} />;
  if (item && !can(session, ...item.perms))
    return <Empty title="当前角色无权访问此页">联系账号管理员调整角色。</Empty>;
  if (path === "/") return <DashboardRoute session={session} />;
  if (
    path === "/settings/integrations" ||
    matchPath("/settings/integrations/:tab", path)
  )
    return (
      <IntegrationPage key={path} session={session} page={path.split("/")[3]} />
    );
  if (path === "/research") return <ResearchHomeRoute session={session} />;
  const task = matchPath("/research/:id", path);
  if (task)
    return <ResearchDetailRoute key={task.id} id={task.id} session={session} />;
  if (
    (path === "/tasks" || path.startsWith("/tasks/")) &&
    roleOf(session.roles) === "employee"
  )
    return (
      <Empty title="当前角色无权访问此页">
        <Link to="/research">返回商品研究</Link>
      </Empty>
    );
  if (path === "/tasks") return <Historical />;
  const old = matchPath("/tasks/:id", path);
  if (old) return <Historical id={old.id} />;
  const editing = matchPath("/knowledge/scripts/:id/edit", path);
  if (path === "/knowledge/scripts/new" || editing) {
    if (!can(session, "script.create"))
      return <Empty title="当前角色无权编辑脚本" />;
    return editing ? (
      <EditScriptPage key={editing.id} id={editing.id} session={session} />
    ) : (
      <NewScriptPage />
    );
  }
  const script = matchPath("/knowledge/scripts/:id", path);
  if (script)
    return <ScriptPage key={script.id} id={script.id} session={session} />;
  if (item?.path === path && path.startsWith("/knowledge/"))
    return (
      <LibraryRoute
        key={path}
        tab={path.split("/")[2] as Library}
        session={session}
      />
    );
  if (path === "/settings/accounts") return <AccountsRoute session={session} />;
  if (path === "/settings/memory") return <LibraryRoute tab="memory" session={session} settings />;
  return (
    <Empty title="页面不存在">
      <Link to="/">回到商品研究</Link>
    </Empty>
  );
}

function fitWorkspaceViewport(frame: HTMLDivElement | null) {
  const viewport = window.visualViewport;
  if (!frame || !viewport) return;

  const update = () => {
    // Pinch zoom shrinks the visible area while leaving the layout viewport unchanged.
    const reflow = viewport.scale > 1 && viewport.width >= 320;
    frame.style.setProperty("--workspace-width", reflow ? `${viewport.width}px` : "");
    frame.style.setProperty("--workspace-height", reflow ? `${viewport.height}px` : "");
    frame.style.setProperty("--workspace-left", reflow ? `${viewport.offsetLeft}px` : "");
    frame.style.setProperty("--workspace-top", reflow ? `${viewport.offsetTop}px` : "");
  };
  update();
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
  return () => {
    viewport.removeEventListener("resize", update);
    viewport.removeEventListener("scroll", update);
  };
}

function WorkspaceFrame({ children }: { children: ReactNode }) {
  return (
    <div className="workspace-viewport" ref={fitWorkspaceViewport}>
      <div className="workspace">{children}</div>
    </div>
  );
}

export function Studio() {
  const session = usePageRead("session", getSession),
    { path } = useRouter();
  const [mobile, setMobile] = useState(false),
    [expired, setExpired] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null),
    drawer = useRef<HTMLElement>(null);
  const action = useAction();
  useEffect(() => {
    setUnauthorizedHandler(() => {
      setExpired(true);
      setMobile(false);
    });
    return () => setUnauthorizedHandler(null);
  }, []);
  useEffect(() => {
    setMobile(false);
  }, [path]);
  useEffect(() => {
    if (!mobile) return;
    const button = menuButton.current;
    if (!button?.offsetWidth) {
      setMobile(false);
      return;
    }
    const old = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    drawer.current?.querySelector<HTMLButtonElement>("button")?.focus();
    function key(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setMobile(false);
        return;
      }
      if (e.key !== "Tab") return;
      const targets = drawer.current?.querySelectorAll<HTMLElement>(
        "a[href], button:not(:disabled)",
      );
      if (!targets?.length) return;
      const first = targets[0],
        last = targets[targets.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        last.focus();
        e.preventDefault();
      }
      if (!e.shiftKey && document.activeElement === last) {
        first.focus();
        e.preventDefault();
      }
    }
    const resize = new ResizeObserver(() => {
      if (!button.offsetWidth) setMobile(false);
    });
    resize.observe(button);
    window.addEventListener("keydown", key);
    return () => {
      document.body.style.overflow = old;
      window.removeEventListener("keydown", key);
      resize.disconnect();
      if (button.offsetWidth) button.focus();
    };
  }, [mobile]);
  const s = session.data,
    item = itemFor(path);
  useEffect(() => {
    const title = !s
      ? item?.label || "工作台"
      : s.authenticated && !expired
        ? item?.label || "工作台"
        : "登录";
    document.title = title + " · 达人研究台";
  }, [item, s, expired]);
  if (!s)
    return (
      <main className="splash glass">
        <Brand />
        {session.error ? (
          <Problem text={session.error} retry={session.reload} />
        ) : (
          <Loading />
        )}
      </main>
    );
  if (!s.authenticated || expired)
    return (
      <Login
        onLogin={(next) => {
          if (next.user?.id) setBuyinAuthorizationDeferred(next.user.id, false);
          session.setData(next);
          setExpired(false);
        }}
      />
    );
  const group = navGroups.find((g) => item && g.items.includes(item));
  return (
    <WorkspaceFrame>
      <a className="skip" href="#studio-main">
        跳至正文
      </a>
      {mobile && (
        <button
          className="scrim"
          aria-label="收起导航"
          onClick={() => setMobile(false)}
        />
      )}
      <aside
        ref={drawer}
        id="studio-navigation"
        className={"sidebar glass" + (mobile ? " mobile-open" : "")}
        aria-label="工作台导航"
        role={mobile ? "dialog" : undefined}
        aria-modal={mobile || undefined}
      >
        <div className="brand-row">
          <Link to="/">
            <Brand />
          </Link>
          <button
            className="mobile-toggle icon-button"
            aria-label="关闭导航"
            onClick={() => setMobile(false)}
          >
            <X />
          </button>
        </div>
        <nav>
          {navGroups.map((g) => {
            const visible = g.items.filter((i) => can(s, ...i.perms));
            return (
              visible.length > 0 && (
                <div className="nav-group" key={g.name}>
                  <h2>{g.name}</h2>
                  {visible.map((i) => (
                    <Link
                      to={i.path}
                      key={i.path}
                      current={i.path === item?.path ? "page" : undefined}
                      className={
                        "nav-link" + (i.path === item?.path ? " selected" : "")
                      }
                      onClick={() => setMobile(false)}
                    >
                      <i.icon size={18} strokeWidth={1.7} />
                      {i.label}
                      {i.path === item?.path && <span className="nav-dot" />}
                    </Link>
                  ))}
                </div>
              )
            );
          })}
        </nav>
        <div className="identity">
          <div className="avatar">{(s.name || "用").slice(0, 1)}</div>
          <span className="grow">
            <strong>{s.name}</strong>
            <small>{roleLabel(s.roles)}</small>
          </span>
          <button
            className="icon-button"
            title="退出账号"
            aria-label="退出账号"
            disabled={action.pending}
            onClick={() =>
              action.run(async () => {
                const next = await logout();
                session.setData(next);
                setMobile(false);
              })
            }
          >
            <LogOut size={16} />
          </button>
        </div>
        <Problem text={action.error} />
      </aside>
      <main className="main-column" id="studio-main" tabIndex={-1}>
        <div className="topline">
          <button
            ref={menuButton}
            aria-label="打开导航"
            aria-controls="studio-navigation"
            aria-expanded={mobile}
            className="mobile-toggle icon-button"
            onClick={() => setMobile(true)}
          >
            <Menu size={20} />
          </button>
          <span>{group?.name || "工作台"}</span>
          <ChevronRight size={13} />
          <b>{item?.label || "工作台"}</b>
        </div>
        <RouteBoundary key={path}>
          <Suspense fallback={<Loading />}>
            <Route session={s} />
          </Suspense>
        </RouteBoundary>
      </main>
      {s.user?.id && can(s, "user.manage") && <BuyinAuthorizationPrompt key={s.user.id} userId={s.user.id} />}
    </WorkspaceFrame>
  );
}
