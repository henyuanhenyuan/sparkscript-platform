import type {
  AdminUser,
  CollectionStatus,
  CreatorList,
  CreatorRecord,
  HookInput,
  HookRecord,
  KnowledgeKind,
  KnowledgeRebuild,
  KnowledgeResponse,
  McpServerList,
  MemoryList,
  MemoryRecord,
  MemoryScope,
  PipelinePlan,
  ProductTask,
  RpaStatus,
  ScriptDetail,
  ScriptRecord,
  ScriptStatus,
  Session,
  Skill,
  SkillList,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

let unauthorizedHandler: (() => void) | null = null;
let lastUnauthorizedAt = 0;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

export function triggerUnauthorized(): void {
  const now = Date.now();
  if (now - lastUnauthorizedAt < 1_500) return;
  lastUnauthorizedAt = now;
  unauthorizedHandler?.();
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
  if (init.method && init.method !== "GET" && init.method !== "HEAD") {
    headers["X-Requested-With"] = "fetch";
  }
  if (init.body && !(init.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    ...init,
    headers,
    credentials: "same-origin",
    cache: "no-store",
  });
  const body = (await response.json().catch((error: unknown) => {
    if (init.signal?.aborted) throw error;
    if (response.ok && response.status !== 204) {
      throw new ApiError("服务返回的数据无法读取，请重试。", response.status);
    }
    return {};
  })) as { error?: unknown } | null;
  if (!response.ok) {
    // 登录失败也返回 401，不能把这条当成会话失效
    if (response.status === 401 && !(path === "/api/session" && init.method === "POST")) {
      triggerUnauthorized();
    }
    const message = typeof body?.error === "string" && body.error.trim()
      ? body.error
      : "请求失败，请稍后重试";
    throw new ApiError(message, response.status);
  }
  return body as T;
}

const get = <T>(path: string, signal?: AbortSignal) => request<T>(path, { signal });
const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
const patch = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "PATCH", body: body === undefined ? undefined : JSON.stringify(body) });
const put = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "PUT", body: body === undefined ? undefined : JSON.stringify(body) });
const del = <T>(path: string) => request<T>(path, { method: "DELETE" });

const id = (value: string) => encodeURIComponent(value);

const postForm = <T>(path: string, body: FormData) =>
  request<T>(path, { method: "POST", body });
export const api = { get, post, patch, put, del, postForm };

/* session & accounts */
export const getSession = (signal?: AbortSignal) => get<Session>("/api/session", signal);
export const login = (email: string, password: string) =>
  post<Session>("/api/session", { email, password });
export const logout = () => del<Session>("/api/session");
export const changePassword = (payload: { currentPassword: string; newPassword: string }) =>
  post<{ ok: boolean }>("/api/session/password", payload);
export const getUsers = (signal?: AbortSignal) => get<{ users: AdminUser[] }>("/api/users", signal);
export const createUser = (payload: { email: string; name: string; password: string; roles: string[] }) =>
  post<{ user: AdminUser }>("/api/users", payload);
export const updateUser = (
  userId: string,
  payload: { name?: string; password?: string; is_active?: boolean; roles?: string[] },
) => patch<{ user: AdminUser }>(`/api/users/${id(userId)}`, payload);
export const deleteUser = (userId: string) => del<{ deleted: string }>(`/api/users/${id(userId)}`);

/* product tasks */
export const getProductTasks = () =>
  get<{ tasks: ProductTask[]; collectionStatus: CollectionStatus }>("/api/product-tasks");
export const getProductTask = (taskId: string) =>
  get<{
    task: ProductTask;
    pipeline: PipelinePlan;
    exclusionMemories: Array<{ id: string; title: string; content: string; updatedAt: string }>;
    rpa: RpaStatus | null;
    rpaRuntime: { agentOnline: boolean; yingdaoOnline: boolean };
  }>(`/api/product-tasks/${id(taskId)}`);

/* scripts */
export const getScriptDetail = (scriptId: string) =>
  get<ScriptDetail>(`/api/scripts/${id(scriptId)}`);

/* feedback / reviews / decisions */
export type FeedbackFields = {
  proposedText: string;
  proposedVisual: string;
  reason: string;
  tags: string[];
  referenceUrl: string;
};
export const approveScript = (scriptId: string, expectedVersion: number) =>
  post<{ script: ScriptRecord }>(`/api/scripts/${id(scriptId)}/approve`, { expectedVersion });

/* knowledge */
export const getKnowledge = (params: { q?: string; kind?: KnowledgeKind | ""; limit?: number }, signal?: AbortSignal) => {
  const search = new URLSearchParams();
  if (params.q) search.set("q", params.q);
  if (params.kind) search.set("kind", params.kind);
  search.set("limit", String(params.limit ?? 10));
  return get<KnowledgeResponse>(`/api/knowledge?${search.toString()}`, signal);
};
export const reindexKnowledge = () => post<KnowledgeRebuild>("/api/knowledge/reindex");

/* creators */
export type CreatorInput = {
  name: string;
  summary?: string;
  style?: string;
  videoUrls?: string[];
  tags?: string[];
  category?: string;
  platform?: string;
  profileUrl?: string;
  followers?: number | null;
  notes?: string;
  status?: "active" | "archived";
};
export const getCreators = (params: { status?: string; q?: string; category?: string } = {}, signal?: AbortSignal) => {
  const search = new URLSearchParams();
  if (params.status) search.set("status", params.status);
  if (params.q) search.set("q", params.q);
  if (params.category) search.set("category", params.category);
  return get<CreatorList>(`/api/creators${search.toString() ? `?${search.toString()}` : ""}`, signal);
};
export const createCreator = (payload: CreatorInput) =>
  post<{ creator: CreatorRecord }>("/api/creators", payload);
export const updateCreator = (creatorId: string, payload: CreatorInput & { expectedRevision: number }) =>
  patch<{ creator: CreatorRecord }>(`/api/creators/${id(creatorId)}`, payload);

/* hooks */
export const getHooks = (filters: Record<string, string> = {}, signal?: AbortSignal) => {
  const search = new URLSearchParams(Object.entries(filters).filter(([, value]) => value)).toString();
  return get<{ hooks: HookRecord[] }>(`/api/hooks${search ? `?${search}` : ""}`, signal);
};
export const createHook = (payload: HookInput) => post<{ hook: HookRecord }>("/api/hooks", payload);
export const updateHook = (hookId: string, payload: HookInput & { expectedRevision: number }) =>
  patch<{ hook: HookRecord }>(`/api/hooks/${id(hookId)}`, payload);

/* collections */
export type CollectionInput = {
  kind: "video" | "phrase";
  title: string;
  sourceUrl?: string;
  publishedOn?: string;
  category?: string;
  sellingPoints?: string[];
  transcript?: string;
  notes?: string;
  structure?: Array<Record<string, unknown>>;
  shoppingCart?: boolean;
  creator?: string;
  followers?: number | null;
  openingBorrowable?: boolean;
  productBorrowable?: boolean;
  goldenQuote?: string;
  applicableCategories?: string[];
  status?: "active" | "archived";
};

/* memories */
export const getMemories = (params: { scope?: string; status?: string; q?: string } = {}, signal?: AbortSignal) => {
  const search = new URLSearchParams();
  if (params.scope) search.set("scope", params.scope);
  if (params.status) search.set("status", params.status);
  if (params.q) search.set("q", params.q);
  return get<MemoryList>(`/api/memories${search.toString() ? `?${search.toString()}` : ""}`, signal);
};
export const createMemory = (payload: { scope: MemoryScope; scopeValue: string; title: string; content: string }) =>
  post<{ memory: MemoryRecord }>("/api/memories", payload);
export const updateMemory = (
  memoryId: string,
  payload: { title: string; content: string; status: "active" | "archived"; expectedRevision: number },
) => patch<{ memory: MemoryRecord }>(`/api/memories/${id(memoryId)}`, payload);

export const getMcpServers = (signal?: AbortSignal) => get<McpServerList>("/api/mcp-servers", signal);
export const saveMcpServer = (payload: {
  id?: string;
  name: string;
  url: string;
  note?: string;
  enabled?: boolean;
  token?: string;
}) => {
  const { id: serverId, ...body } = payload;
  return serverId
    ? patch<{ server: McpServerList["servers"][number] }>(`/api/mcp-servers/${id(serverId)}`, body)
    : post<{ server: McpServerList["servers"][number] }>("/api/mcp-servers", body);
};
export const deleteMcpServer = (serverId: string) => del<{ deleted: string }>(`/api/mcp-servers/${id(serverId)}`);
export const testMcpServer = (serverId: string) =>
  post<{ online: boolean; message: string }>(`/api/mcp-servers/${id(serverId)}/test`);

export const getSkills = (signal?: AbortSignal) => get<SkillList>("/api/skills", signal);
export const saveSkill = (payload: {
  id?: string;
  name: string;
  description?: string;
  prompt: string;
  enabled?: boolean;
  expectedRevision?: number;
}) => {
  const { id: skillId, ...body } = payload;
  return skillId
    ? patch<{ skill: Skill }>(`/api/skills/${id(skillId)}`, body)
    : post<{ skill: Skill }>("/api/skills", body);
};
export const deleteSkill = (skillId: string) => del<{ deleted: string }>(`/api/skills/${id(skillId)}`);

export type { ScriptStatus };
