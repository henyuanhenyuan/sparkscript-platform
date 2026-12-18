import { lazy, Suspense } from "react";
import { api, getMcpServers, getSkills } from "../core/api";
import { Link } from "../core/router";
import type { McpServer, Session, Skill } from "../core/types";
import type { HttpConnection } from "./HttpConnections";
import type { ModelConfig } from "./model-config";
import { can, Empty, Loading, useLoad } from "./shared";

const Connections = lazy(() => import("./Connections").then(({ Connections }) => ({ default: Connections })));
const HttpConnections = lazy(() => import("./HttpConnections").then(({ HttpConnections }) => ({ default: HttpConnections })));
const ModelSettings = lazy(() => import("./ModelSettings").then(({ ModelSettings }) => ({ default: ModelSettings })));

const integrations = [
  { tab: "http", label: "HTTP 与数据源", perms: ["user.manage"] },
  { tab: "mcp", label: "MCP 连接", perms: ["mcp.manage", "user.manage"] },
  { tab: "skills", label: "Skill 管理", perms: ["skill.read", "skill.manage", "user.manage"] },
  { tab: "model", label: "模型设置", perms: ["user.manage"] },
] as const;

function HttpConnectionsRoute() {
  const result = useLoad("http-integrations", (signal) =>
    api.get<{ connections: HttpConnection[] }>("/api/integrations", signal),
  );
  return (
    <Suspense fallback={<Loading />}>
      <HttpConnections result={result} />
    </Suspense>
  );
}

function ModelSettingsRoute() {
  const result = useLoad("research-model", (signal) =>
    api.get<ModelConfig>("/api/research-model", signal),
    true,
  );
  return (
    <Suspense fallback={<Loading />}>
      <ModelSettings result={result} />
    </Suspense>
  );
}

function ConnectionsRoute({ tab, session }: { tab: "mcp" | "skills"; session: Session }) {
  const result = useLoad<(McpServer | Skill)[]>(tab, async (signal) =>
    tab === "mcp" ? (await getMcpServers(signal)).servers : (await getSkills(signal)).skills,
    true,
  );
  return (
    <Suspense fallback={<Loading />}>
      <Connections tab={tab} session={session} result={result} />
    </Suspense>
  );
}

export function IntegrationPage({ page, session }: { page?: string; session: Session }) {
  const items = integrations.filter((item) => can(session, ...item.perms));
  const active = page ? items.find((item) => item.tab === page)?.tab : items[0]?.tab;
  if (!active) return <Empty title="当前角色无权访问该接口设置" />;
  return (
    <>
      <nav className="integration-tabs" aria-label="接口设置">
        {items.map((item) => (
          <Link
            key={item.tab}
            to={"/settings/integrations/" + item.tab}
            className={item.tab === active ? "current" : undefined}
          >
            {item.label}
          </Link>
        ))}
      </nav>
      {active === "http" ? (
        <HttpConnectionsRoute />
      ) : active === "model" ? (
        <ModelSettingsRoute />
      ) : (
        <ConnectionsRoute key={active} tab={active} session={session} />
      )}
    </>
  );
}
