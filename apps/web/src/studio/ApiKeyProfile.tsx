import { useState, type FormEvent } from "react";
import { Cpu } from "lucide-react";
import { api } from "../core/api";
import type { ModelConfig, ModelProfile } from "./model-config";
import { Field, Problem } from "./shared";

export function ApiKeyProfile({ profile, active, busy, saving, error, clearError, run, saved }: {
  profile: ModelProfile;
  active: boolean;
  busy: boolean;
  saving: boolean;
  error: string;
  clearError: () => void;
  run: (work: () => Promise<void>) => Promise<void>;
  saved: (config: ModelConfig) => void;
}) {
  const [key, setKey] = useState("");
  const apiKey = key.trim();
  const canSubmit = !busy && (Boolean(apiKey) || (profile.apiKeySet && !active));

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    await run(async () => {
      const config = await api.put<ModelConfig>("/api/research-model/api-key", { apiKey });
      setKey("");
      saved(config);
    });
  }

  return (
    <article className="model-card">
      <div className="model-line">
        <Cpu size={20} />
        <div className="grow">
          <h3>{profile.label}</h3>
          <p>{profile.model ? "已配置模型：" + profile.model : "保存 API Key 后自动选择并启用模型。"}</p>
        </div>
        {active && <span className="pill">当前使用</span>}
      </div>
      <form className="model-controls" onSubmit={submit}>
        <Field label="API Key">
          <input type="password" autoComplete="new-password" autoCapitalize="none" spellCheck={false}
            value={key} disabled={busy} required={!profile.apiKeySet} maxLength={4096}
            placeholder={profile.apiKeySet ? "已保存，可填写新密钥" : "输入你的 API Key"}
            onChange={(event) => {
              setKey(event.target.value);
              if (error) clearError();
            }} />
        </Field>
        <button className="primary" disabled={!canSubmit}>
          {saving ? "正在验证…" : "保存并启用"}
        </button>
      </form>
      <Problem text={error} />
    </article>
  );
}
