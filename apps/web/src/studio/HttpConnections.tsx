import { useState, type FormEvent } from "react";
import { Cable, ChevronDown, KeyRound, Plus } from "lucide-react";
import { api } from "../core/api";
import { DouyinCliConnection } from "./DouyinCliConnection";
import {
  Empty,
  Field,
  Header,
  Loading,
  Problem,
  useAction,
  value,
  type LoadResult,
} from "./shared";

type Kind = "http" | "llm" | "source";
export type HttpConnection = {
  id: string;
  name: string;
  kind: Kind;
  baseUrl: string;
  model?: string;
  hasKey: boolean;
  enabled: boolean;
  configured?: boolean;
};
type Use = { label: string; kind: Kind; scope: string };
const uses: Record<string, Use> = {
  "api-chat": {
    label: "API 模型",
    kind: "llm",
    scope: "可指定 OpenAI 兼容服务的地址和模型。在「模型设置」填写 API Key 后启用。",
  },
  tikhub: {
    label: "TikHub",
    kind: "source",
    scope: "为视频采集提供 TikHub 根地址和访问密钥。",
  },
  searxng: {
    label: "SearXNG",
    kind: "source",
    scope: "为全网线索搜索提供搜索服务根地址，可选填访问密钥。",
  },
  discovery: {
    label: "全网带货视频采样",
    kind: "http",
    scope: "使用此 HTTP POST 地址采集商品视频，返回本阶段约定的 JSON 报告。",
  },
  buyin: {
    label: "百应 GMV 排名",
    kind: "http",
    scope: "使用此 HTTP POST 地址读取授权百应报告，返回成交数据和抖音作品链接。",
  },
  benchmarks: {
    label: "全网相似内容对标检索",
    kind: "http",
    scope: "接收原商品链接、主卖点和品类，检索多个平台的相似内容。",
  },
};
const kindName: Record<Kind, string> = {
  llm: "OpenAI 兼容",
  source: "数据源",
  http: "HTTP",
};
const customNote =
  "自定义连接由相应工具按标识使用。要直接接入采集流程，请选择对应的阶段。";
const path = (id: string) => "/api/integrations/" + encodeURIComponent(id);

function ConnectionEditor({
  record,
  existing,
  openExisting,
  saved,
  close,
}: {
  record?: HttpConnection;
  existing: Set<string>;
  openExisting: (id: string) => void;
  saved: () => void;
  close: () => void;
}) {
  const [use, setUse] = useState(
      record && uses[record.id] ? record.id : "custom",
    ),
    [kind, setKind] = useState<Kind>(record?.kind || "http");
  const [enabled, setEnabled] = useState(record?.enabled ?? true);
  const action = useAction(),
    preset = uses[use];
  const type = preset?.kind || kind;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget),
      id = record?.id || (preset ? use : value(f, "id")),
      secret = String(f.get("key") || "");
    await action.run(async () => {
      if (f.has("clearKey") && secret)
        throw Error("请选择清除密钥或录入新密钥。");
      if (!record && existing.has(id))
        throw Error("该标识已有配置，请编辑已有连接。");
      if (!preset && uses[id])
        throw Error("该标识已有固定用途，请在业务用途里选择。");
      await api.put(path(id), {
        name: value(f, "name"),
        kind: type,
        baseUrl: value(f, "base"),
        model: type === "llm" ? value(f, "model") : "",
        enabled: f.has("enabled"),
        ...(secret
          ? { apiKey: secret }
          : f.has("clearKey")
            ? { apiKey: "" }
            : {}),
      });
      saved();
    });
  }
  return (
    <form className="editor" onSubmit={submit}>
      <h3>{record ? "编辑接口" : "添加接口"}</h3>
      <div className="form-grid">
        <Field label="业务用途">
          <select
            disabled={!!record}
            value={use}
            onChange={(e) => {
              const id = e.target.value;
              if (existing.has(id) && id !== "custom") openExisting(id);
              else setUse(id);
            }}
          >
            <option value="custom">自定义工具连接</option>
            {Object.entries(uses).map(([k, v]) => (
              <option key={k} value={k}>
                {v.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="连接标识">
          <input
            key={use}
            name="id"
            defaultValue={record?.id || (preset ? use : "")}
            readOnly={!!record || !!preset}
            pattern="[a-z][a-z0-9\-]{1,63}"
            title="2 至 64 位，小写字母开头，可使用数字和连字符。"
            placeholder="例如 team-service"
            required
          />
        </Field>
        <Field label="显示名称">
          <input
            key={use}
            name="name"
            required
            maxLength={100}
            defaultValue={record?.name || preset?.label || ""}
          />
        </Field>
        <Field label="接口类型">
          <select
            value={type}
            disabled={!!preset}
            onChange={(e) => setKind(e.target.value as Kind)}
          >
            {Object.entries(kindName).map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label={
            ["discovery", "buyin", "benchmarks"].includes(use)
              ? "阶段服务完整 POST 地址"
              : "服务根地址"
          }
          wide
        >
          <input
            key={use}
            name="base"
            required={enabled}
            maxLength={1500}
            type="url"
            pattern="https?://.+"
            placeholder={type === "llm" ? "https://…/v1" : "https://…"}
            defaultValue={record?.baseUrl || (use === "api-chat" ? "https://api.openai.com/v1" : "")}
          />
        </Field>
        {type === "llm" && (
          <Field label="模型名">
            <input
              name="model"
              required={enabled && use === "api-chat"}
              maxLength={180}
              defaultValue={record?.model}
            />
          </Field>
        )}
        <Field
          label={
            record?.hasKey
              ? "API 密钥（地址和类型不变时留空保留）"
              : "API 密钥（服务需要时填写）"
          }
        >
          <input
            name="key"
            type="password"
            autoComplete="new-password"
            autoCapitalize="none"
            spellCheck={false}
          />
        </Field>
        {record?.hasKey && (
          <label className="checkline">
            <input name="clearKey" type="checkbox" />
            清除已保存的密钥
          </label>
        )}
        <label className="checkline">
          <input
            name="enabled"
            type="checkbox"
            checked={enabled}
            onChange={(e) => setEnabled(e.target.checked)}
          />
          启用此连接
        </label>
        <p className="hint wide">{preset?.scope || customNote}</p>
      </div>
      <Problem text={action.error} />
      <div className="actions">
        <button className="primary" disabled={action.pending}>
          保存连接
        </button>
        <button type="button" disabled={action.pending} onClick={close}>
          取消
        </button>
      </div>
    </form>
  );
}

export function HttpConnections({ result }: { result: LoadResult<{ connections: HttpConnection[] }> }) {
  const [edit, setEdit] = useState<string | null>(null),
    [remove, setRemove] = useState<string | null>(null),
    [note, setNote] = useState<{ text: string; success: boolean } | null>(null);
  const action = useAction(),
    rows = result.data?.connections,
    selected = rows?.find((c) => c.id === edit);
  return (
    <>
      <Header
        title="HTTP 与数据源"
        detail="管理 HTTP 服务、OpenAI 兼容接口和采集数据源的访问密钥。"
        action={
          <button
            className="primary"
            disabled={!rows}
            onClick={() => setEdit(":new")}
          >
            <Plus size={16} />
            添加接口
          </button>
        }
      />
      <DouyinCliConnection />
      <section className="glass sheet">
        <div className="section-head">
          <h2>
            接口连接 <small>{rows?.length ?? "—"}</small>
          </h2>
        </div>
        {edit && rows && (
          <ConnectionEditor
            key={edit}
            record={selected}
            existing={new Set(rows.map((r) => r.id))}
            openExisting={setEdit}
            saved={() => {
              setNote({ text: "接口配置已保存。", success: true });
              setEdit(null);
              result.reload();
            }}
            close={() => setEdit(null)}
          />
        )}
        <Problem text={action.error} />
        {note && (
          <p className={note.success ? "success" : "hint"} role="status">
            {note.text}
          </p>
        )}
        {result.error ? (
          <Problem text={result.error} retry={result.reload} />
        ) : !rows ? (
          <Loading />
        ) : !rows.length ? (
          <Empty title="尚未登记接口">
            添加连接时可指定采集环节、API 模型或自定义工具用途。
          </Empty>
        ) : (
          rows.map((c) => (
            <details className="asset" key={c.id}>
              <summary>
                <Cable size={18} />
                <span className="grow">
                  <strong>{c.name}</strong>
                  <small>
                    {kindName[c.kind]} · {c.id}
                  </small>
                </span>
                <span className="pill">
                  {c.configured === false
                    ? "部署默认"
                    : c.enabled
                      ? "已启用"
                      : "已停用"}
                </span>
                <ChevronDown size={15} />
              </summary>
              <p className="verbatim">
                {c.baseUrl}
                {c.model && " · " + c.model}
              </p>
              <p className="hint">{uses[c.id]?.scope || customNote}</p>
              <div className="actions">
                <KeyRound size={14} />
                <small>
                  {c.configured === false
                    ? "使用部署凭据"
                    : c.hasKey
                      ? "已配置密钥"
                      : "未配置密钥"}
                </small>
                <button
                  onClick={() => {
                    setEdit(c.id);
                    setRemove(null);
                  }}
                >
                  编辑
                </button>
                <button
                  disabled={
                    c.configured === false ||
                    !c.enabled ||
                    !c.baseUrl ||
                    action.pending
                  }
                  onClick={() =>
                    action.run(async () => {
                      setNote(null);
                      const reply = await api.post<{
                        ok: boolean;
                        probeUnsupported?: boolean;
                        message: string;
                      }>(path(c.id) + "/test");
                      if (!reply.ok && !reply.probeUnsupported)
                        throw Error(reply.message || "接口测试未通过。");
                      setNote({ text: c.name + " · " + reply.message, success: reply.ok });
                    })
                  }
                >
                  测试连接
                </button>
                <button
                  disabled={c.configured === false}
                  onClick={() => setRemove(c.id)}
                >
                  {uses[c.id] ? "恢复部署默认值" : "删除"}
                </button>
              </div>
              {remove === c.id && (
                <div className="actions">
                  <span>
                    {uses[c.id]
                      ? "清除已保存的覆盖配置并恢复部署默认值？"
                      : "确认删除“" + c.name + "”的连接配置？"}
                  </span>
                  <button onClick={() => setRemove(null)}>取消</button>
                  <button
                    disabled={action.pending}
                    onClick={() =>
                      action.run(async () => {
                        setNote(null);
                        await api.del(path(c.id));
                        setRemove(null);
                        if (edit === c.id) setEdit(null);
                        setNote({
                          text: uses[c.id]
                            ? "已恢复部署默认值。"
                            : "接口配置已删除。",
                          success: true,
                        });
                        result.reload();
                      })
                    }
                  >
                    确认
                  </button>
                </div>
              )}
            </details>
          ))
        )}
      </section>
    </>
  );
}
