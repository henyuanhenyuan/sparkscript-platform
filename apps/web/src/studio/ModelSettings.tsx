import { useState } from "react";
import { Cpu, Layers3, RefreshCw } from "lucide-react";
import { api } from "../core/api";
import { Field, Header, Loading, Problem, useAction, type LoadResult } from "./shared";
import { ApiKeyProfile } from "./ApiKeyProfile";
import type { ModelCatalog, ModelConfig, ModelProfile } from "./model-config";

type RunAction = (work: () => Promise<void>) => Promise<void>;
type Operation = "all" | "local-catalog" | "local-switch" | "embedding-catalog" | "embedding-switch" | "api-key";

function LocalProfile({ profile, active, busy, detecting, error, run, change }: {
  profile: ModelProfile;
  active: boolean;
  busy: boolean;
  detecting: boolean;
  error: string;
  run: RunAction;
  change: (model: string) => Promise<void>;
}) {
  const [catalog, setCatalog] = useState<ModelCatalog>(profile);
  const [model, setModel] = useState(() => profile.models.some((row) => row.name === profile.model)
    ? profile.model : profile.models[0]?.name || "");
  async function detect() {
    await run(async () => {
      const reply = await api.post<ModelCatalog>("/api/research-model/detect", { mode: "test" });
      setCatalog(reply);
      if (!reply.online) throw Error(reply.message);
      setModel((previous) => reply.models.some((row) => row.name === previous) ? previous : reply.models[0]?.name || "");
    });
  }
  return (
    <article className="model-card">
      <div className="model-line">
        <Cpu size={20} />
        <div className="grow">
          <h3>{profile.label}</h3>
          <p>{profile.model ? "已选模型：" + profile.model : "尚未选择模型"}</p>
          <small>{profile.baseUrl || "尚未配置推理服务"}</small>
        </div>
        {active && <span className="pill">当前使用</span>}
      </div>
      <div className="model-controls">
        <Field label="可用对话模型">
          <select value={model} disabled={!catalog.online || busy || !catalog.models.length}
            onChange={(event) => setModel(event.target.value)}>
            {!catalog.models.length && <option value="">{catalog.online ? "未检测到对话模型" : "等待检测可用模型"}</option>}
            {catalog.models.map((row) => <option key={row.name} value={row.name}>{row.name}</option>)}
          </select>
        </Field>
        <div className="actions">
          <button disabled={busy || !profile.baseUrl} onClick={detect}>
            <RefreshCw size={14} />{detecting ? "检测中…" : "重新检测"}
          </button>
          <button className="primary" disabled={!catalog.online || !model || busy ||
              (active && model === profile.model)}
            onClick={() => change(model)}>切换模型</button>
        </div>
      </div>
      <Problem text={error} />
      {catalog.message !== error && <p className="hint" role="status">{catalog.message}</p>}
      {catalog.online && profile.model && !catalog.models.some((row) => row.name === profile.model) && (
        <p className="hint">已选模型不在当前清单中，请选择可用模型后切换。</p>
      )}
    </article>
  );
}

function EmbeddingProfile({ profile, busy, detecting, error, run, change }: {
  profile: ModelConfig["embedding"];
  busy: boolean;
  detecting: boolean;
  error: string;
  run: RunAction;
  change: (model: string) => Promise<void>;
}) {
  const [catalog, setCatalog] = useState<ModelCatalog>(profile);
  const [model, setModel] = useState(() => {
    const compatible = profile.models.filter((row) => !row.dimensions || row.dimensions === profile.dimensions);
    return compatible.some((row) => row.name === profile.model) ? profile.model : compatible[0]?.name || "";
  });
  return (
    <section className="glass sheet model-embedding">
      <div className="model-line">
        <Layers3 size={20} /><div className="grow">
          <h2>知识库嵌入模型（自动检测）</h2>
          <p>{profile.model ? "已选模型：" + profile.model : "尚未选择嵌入模型"}</p>
        </div>
      </div>
      <div className="model-controls">
        <Field label="可用嵌入模型">
          <select value={model} disabled={busy || !catalog.online || !catalog.models.length}
            onChange={(event) => setModel(event.target.value)}>
            {!model && <option value="">{catalog.online ? "未检测到兼容的嵌入模型" : "等待检测嵌入模型"}</option>}
            {catalog.models.map((row) => <option key={row.name} value={row.name}
              disabled={!!row.dimensions && row.dimensions !== profile.dimensions}>
              {row.name}{row.dimensions ? ` · ${row.dimensions} 维${row.dimensions !== profile.dimensions ? "（不兼容）" : ""}` : ""}
            </option>)}
          </select>
        </Field>
        <div className="actions">
          <button disabled={busy} onClick={() => run(async () => {
            const reply = await api.post<ModelCatalog>("/api/research-model/detect", { mode: "test" });
            const models = reply.embeddingModels || [];
            setCatalog({ ...reply, models });
            if (!reply.online) throw Error(reply.message);
            const compatible = models.filter((row) => !row.dimensions || row.dimensions === profile.dimensions);
            setModel((previous) => compatible.some((row) => row.name === previous) ? previous : compatible[0]?.name || "");
          })}><RefreshCw size={14} />{detecting ? "检测中…" : "重新检测"}</button>
          <button className="primary" disabled={busy || !catalog.online || !model || model === profile.model}
            onClick={() => change(model)}>切换嵌入模型</button>
        </div>
      </div>
      <Problem text={error} />
      {(catalog.online || catalog.message !== error) && (
        <p className="hint">{catalog.online ? `自动检测到 ${catalog.models.length} 个嵌入模型。` : catalog.message}</p>
      )}
      <p className="hint">知识库使用 {profile.dimensions} 维向量，保存前会验证兼容性。更换嵌入模型后需重建知识库索引。</p>
    </section>
  );
}

export function ModelSettings({ result: query }: { result: LoadResult<ModelConfig> }) {
  const action = useAction();
  const [operation, setOperation] = useState<Operation | null>(null);
  const [catalogVersion, setCatalogVersion] = useState(0);
  const [notice, setNotice] = useState("");
  const detecting = query.pending || (action.pending && operation === "all");
  const busy = query.pending || action.pending;
  const errorFor = (...kinds: Operation[]) => operation && kinds.includes(operation) ? action.error : "";
  function run(kind: Operation, work: () => Promise<void>) {
    return action.run(async () => {
      setOperation(kind);
      setNotice("");
      await work();
    });
  }
  async function detectAll() {
    await run("all", async () => {
      query.setData(await api.get<ModelConfig>("/api/research-model"));
      // Discard individual probe results even when the server's catalog matches the earlier snapshot.
      setCatalogVersion((version) => version + 1);
    });
  }
  async function change(model: string) {
    await run("local-switch", async () => {
      const saved = await api.put<ModelConfig>("/api/research-model", { mode: "test", model });
      query.setData(saved);
      setNotice("已切换到 " + model + "，后续卖点分析和脚本生成将使用此模型。");
    });
  }
  async function changeEmbedding(model: string) {
    await run("embedding-switch", async () => {
      const saved = await api.put<{ embedModel: string; baseUrl: string; available: ModelCatalog }>(
        "/api/model-settings", { embedModel: model },
      );
      query.updateData((current) => ({
        ...current,
        embeddingModel: saved.embedModel,
        embedding: {
          ...current.embedding, model: saved.embedModel, baseUrl: saved.baseUrl,
          online: saved.available.online, models: saved.available.embeddingModels || [], message: saved.available.message,
        },
      }));
      setNotice("嵌入模型已切换，请在知识库中重建索引。");
    });
  }
  return (
    <>
      <Header
        title="模型设置"
        detail="自动检测可用模型，选择卖点分析、脚本生成和知识库使用的模型。"
        action={<button disabled={busy} onClick={detectAll}>
          <RefreshCw size={15} />{detecting ? "正在检测…" : "重新检测全部"}
        </button>}
      />
      <Problem text={errorFor("all") || query.error} retry={busy ? undefined : detectAll} />
      {!query.data ? (
        detecting && <Loading />
      ) : (
        <>
        <section className="glass sheet">
          <div className="section-head">
            <h2>业务推理模型</h2>
          </div>
          {query.data.profiles.map((profile) => profile.mode === "api" ? (
            <ApiKeyProfile key="api" profile={profile} active={query.data?.mode === "api"} busy={busy}
              saving={action.pending && operation === "api-key"} error={errorFor("api-key")}
              clearError={action.clear} run={(work) => run("api-key", work)}
              saved={(config) => {
                query.setData(config);
                setNotice("API Key 已验证并启用 API 模型。");
              }} />
          ) : (
            <LocalProfile key={catalogVersion + ":" + JSON.stringify(profile)} profile={profile}
              active={query.data?.mode === "test"} busy={busy} detecting={action.pending && operation === "local-catalog"}
              error={errorFor("local-catalog", "local-switch")}
              run={(work) => run("local-catalog", work)} change={change} />
          ))}
          {notice && !action.error && (
            <p className="success" role="status">
              {notice}
            </p>
          )}
        </section>
        <EmbeddingProfile key={catalogVersion + ":" + JSON.stringify(query.data.embedding)}
          profile={query.data.embedding} busy={busy} detecting={action.pending && operation === "embedding-catalog"}
          error={errorFor("embedding-catalog", "embedding-switch")}
          run={(work) => run("embedding-catalog", work)} change={changeEmbedding} />
        </>
      )}
    </>
  );
}
