import { useState, type FormEvent } from "react";
import {
  Activity,
  ChevronDown,
  Pencil,
  Plug,
  Plus,
  SlidersHorizontal,
} from "lucide-react";
import * as client from "../core/api";
import type { McpServer, Skill, Session } from "../core/types";
import { DouyinCliConnection } from "./DouyinCliConnection";
import {
  can,
  Empty,
  Field,
  Header,
  Loading,
  Problem,
  useAction,
  value,
  type LoadResult,
} from "./shared";

const mcpStatus = { unknown: "待测试", online: "连接正常", offline: "连接失败" };
export function Connections({ tab, session, result }: {
  tab: "mcp" | "skills";
  session: Session;
  result: LoadResult<(McpServer | Skill)[]>;
}) {
  const mcp = tab === "mcp",
    write = can(
      session,
      ...(mcp
        ? ["mcp.manage", "user.manage"]
        : ["skill.manage", "user.manage"]),
    );
  const [edit, setEdit] = useState<string | null>(null),
    [confirm, setConfirm] = useState(""),
    [test, setTest] = useState("");
  const action = useAction(),
    busy = action.pending || result.pending,
    item = result.data?.find((r) => r.id === edit);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget),
      get = (s: string) => value(f, s),
      enabled = f.has("enabled");
    await action.run(async () => {
      if (mcp) {
        const token = get("token");
        const clearToken = f.has("clearToken");
        if (clearToken && token) throw Error("请选择清除令牌或录入新令牌。");
        await client.saveMcpServer({
          id: item?.id,
          name: get("name"),
          url: get("url"),
          note: get("note"),
          enabled,
          ...(token || clearToken ? { token } : {}),
        });
      } else
        await client.saveSkill({
          id: item?.id,
          name: get("name"),
          description: get("note"),
          prompt: get("prompt"),
          enabled,
          expectedRevision:
            item && "revision" in item ? item.revision : undefined,
        });
      setEdit(null);
      setTest("");
      result.reload();
    });
  }
  return (
    <>
      <Header
        title={mcp ? "MCP 连接" : "Skill 管理"}
        detail={
          mcp
            ? "管理工作台可以调用的工具服务。"
            : "维护团队使用的提示指令与启用状态。"
        }
        action={
          write && (
            <button
              className="primary"
              disabled={busy}
              onClick={() => {
                setEdit("new");
                action.clear();
              }}
            >
              <Plus size={16} />
              {mcp ? "添加服务" : "添加 Skill"}
            </button>
          )
        }
      />
      {mcp && write && <DouyinCliConnection />}
      <section className="sheet glass">
        <div className="section-head">
          <h2>
            {mcp ? "工具服务" : "团队指令"}{" "}
            <small>{result.data?.length ?? "—"}</small>
          </h2>
        </div>
        {edit && (
          <form className="editor" key={edit} onSubmit={submit}>
            <h3>
              {item ? "编辑" : "新增"}
              {mcp ? "服务" : " Skill"}
            </h3>
            <div className="form-grid">
              <Field label="名称">
                <input
                  required
                  name="name"
                  defaultValue={item?.name}
                  maxLength={60}
                />
              </Field>
              {mcp && (
                <Field label="服务地址">
                  <input
                    required
                    name="url"
                    type="url"
                    pattern="https?://.+"
                    maxLength={500}
                    placeholder="https://"
                    defaultValue={item && "url" in item ? item.url : ""}
                  />
                </Field>
              )}
              {mcp && item && "tokenSet" in item && item.tokenSet && (
                <label className="checkline">
                  <input type="checkbox" name="clearToken" />
                  清除已保存的令牌
                </label>
              )}
              <Field label="说明" wide>
                <input
                  name="note"
                  maxLength={500}
                  defaultValue={
                    item && ("note" in item ? item.note : item.description)
                  }
                />
              </Field>
              {mcp ? (
                <Field label="访问令牌（选填，更换服务地址后需重填）" wide>
                  <input
                    name="token"
                    type="password"
                    autoComplete="new-password"
                    maxLength={256}
                  />
                </Field>
              ) : (
                <Field label="执行指令" wide>
                  <textarea
                    required
                    name="prompt"
                    rows={6}
                    defaultValue={item && "prompt" in item ? item.prompt : ""}
                  />
                </Field>
              )}
              <label className="checkline">
                <input
                  type="checkbox"
                  name="enabled"
                  defaultChecked={item?.enabled ?? true}
                />
                启用
              </label>
            </div>
            <div className="actions">
              <button className="primary" disabled={busy}>
                保存
              </button>
              <button
                type="button"
                disabled={action.pending}
                onClick={() => setEdit(null)}
              >
                取消
              </button>
            </div>
          </form>
        )}
        <Problem text={action.error} />
        {test && (
          <p role="status" className="notice">
            {test}
          </p>
        )}
        {result.error ? (
          <Problem text={result.error} retry={result.reload} />
        ) : !result.data ? (
          <Loading />
        ) : !result.data.length ? (
          <Empty title={mcp ? "还没有工具服务" : "还没有团队 Skill"} />
        ) : (
          result.data.map((r) => (
            <details className="asset" key={r.id}>
              <summary>
                {mcp ? <Plug size={18} /> : <SlidersHorizontal size={18} />}
                <span className="grow">
                  <strong>{r.name}</strong>
                  <small>{"url" in r ? r.url : r.description}</small>
                </span>
                <span className="pill">{r.enabled ? "启用" : "停用"}</span>
                <ChevronDown size={15} />
              </summary>
              <p className="verbatim">{"prompt" in r ? r.prompt : r.note}</p>
              {"tokenSet" in r && (
                <p className="hint">
                  {mcpStatus[r.status || "unknown"]} · {r.tokenSet ? "已配置令牌" : "未配置令牌"}
                </p>
              )}
              <div className="actions">
                {write && (
                  <button
                    disabled={busy}
                    onClick={() => {
                      setEdit(r.id);
                      action.clear();
                    }}
                  >
                    <Pencil size={14} />
                    编辑
                  </button>
                )}
                {mcp && write && (
                  <button
                    disabled={busy}
                    onClick={() =>
                      action.run(async () => {
                        setTest("");
                        const v = await client.testMcpServer(r.id);
                        result.reload();
                        const message = r.name + " · " + v.message;
                        if (!v.online) throw Error(message);
                        setTest(message);
                      })
                    }
                  >
                    <Activity size={14} />
                    测试连接
                  </button>
                )}
                {write && (
                  <button disabled={busy} onClick={() => setConfirm(r.id)}>删除</button>
                )}
                {confirm === r.id && (
                  <>
                    <span>确认删除“{r.name}”？</span>
                    <button onClick={() => setConfirm("")}>取消</button>
                    <button
                      disabled={busy}
                      onClick={() =>
                        action.run(async () => {
                          if (mcp) await client.deleteMcpServer(r.id);
                          else await client.deleteSkill(r.id);
                          setConfirm("");
                          setTest("");
                          if (edit === r.id) setEdit(null);
                          result.reload();
                        })
                      }
                    >
                      确认删除
                    </button>
                  </>
                )}
              </div>
            </details>
          ))
        )}
      </section>
    </>
  );
}
