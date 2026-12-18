import { useState } from "react";
import { api } from "../core/api";
import type { CreatorStyleTag } from "../core/types";
import { research, type Research } from "./researchApi";
import type { Save } from "./SourceVideos";
import { Field, Loading, Problem, useAction, useLoad } from "./shared";

type CreatorMode = "library" | "ai";

export function CreatorSelect({
  task,
  save,
  busy,
  candidateMode = false,
  preview = false,
}: {
  task: Research;
  save: Save;
  busy: boolean;
  candidateMode?: boolean;
  preview?: boolean;
}) {
  const list = useLoad("research-creators", () =>
    api.get<{
      creators: { id: string; name: string; style?: string; styleTags?: CreatorStyleTag[] }[];
    }>("/api/research-creators"),
  );
  const mode: CreatorMode = task.creatorMode === "ai" ? "ai" : "library";
  const aiAction = useAction();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState({ name: "", style: "", tags: "" });
  const profile = task.aiCreator;
  const selectedAiTags = profile?.selectedTags ?? profile?.tags ?? [];
  const selected = task.creatorStyleTags || [];
  const creator = list.data?.creators.find((c) => c.id === task.creatorId);
  const offered = creator?.styleTags || [];
  const stale = selected.filter(
    (t) => !offered.some((a) => a.label === t.label && a.source === t.source),
  );
  const renamed = Boolean(
    creator && task.creatorName && creator.name !== task.creatorName,
  );
  const applyTags = (tags: string[]) =>
    save(() => research.selectCreator(task, task.creatorId ?? null, tags));
  function switchMode(next: CreatorMode) {
    if (next === mode) return;
    setEditing(false);
    void save(() => research.selectCreatorMode(task, next));
  }
  function generateAi() {
    setEditing(false);
    void aiAction.run(async () => {
      await save(() => research.generateAiCreator(task));
    });
  }
  function toggleAiTag(tag: string, checked: boolean) {
    const next = checked
      ? [...selectedAiTags, tag]
      : selectedAiTags.filter((item) => item !== tag);
    void save(() => research.selectAiCreatorTags(task, next));
  }
  function startEdit() {
    if (!profile) return;
    setDraft({
      name: profile.name,
      style: profile.style,
      tags: profile.tags.join("、"),
    });
    setEditing(true);
  }
  function saveEdit() {
    const tags = draft.tags
      .split(/[、,，\s]+/)
      .map((tag) => tag.trim())
      .filter(Boolean);
    void aiAction.run(async () => {
      await save(async () => {
        const next = await research.saveAiCreator(task, {
          name: draft.name.trim(),
          style: draft.style.trim(),
          tags,
        });
        setEditing(false);
        return next;
      });
    });
  }
  const disabled = busy || aiAction.pending || preview;

  return (
    <>
      {candidateMode && (
        <fieldset className="style-choice" disabled={disabled}>
          <legend>达人来源</legend>
          <div className="review-row">
            <label>
              <input
                type="radio"
                name="creator-mode"
                checked={mode === "library"}
                onChange={() => switchMode("library")}
              />
              <span><b>达人库</b><small>从达人库选择一位达人，使用其风格</small></span>
            </label>
            <label>
              <input
                type="radio"
                name="creator-mode"
                checked={mode === "ai"}
                onChange={() => switchMode("ai")}
              />
              <span><b>AI 生成达人</b><small>按本任务搜索到的视频口播生成虚拟达人</small></span>
            </label>
          </div>
        </fieldset>
      )}
      {mode === "library" ? (
        <div className="creator-select">
          {list.error && <Problem text={list.error} retry={list.reload} />}
          {!list.data ? (
            <Loading />
          ) : (
            <>
              <Field label={candidateMode ? "选择达人" : "达人库"}>
                <select
                  disabled={disabled}
                  value={task.creatorId || ""}
                  onChange={(e) => {
                    const creatorId = e.target.value || null;
                    void save(() => research.selectCreator(task, creatorId));
                  }}
                >
                  <option value="">未指定 · 生成通用稿</option>
                  {task.creatorId &&
                    !list.data.creators.some((c) => c.id === task.creatorId) && (
                      <option value={task.creatorId}>
                        {task.creatorName || "原选达人"}（原选择）
                      </option>
                    )}
                  {list.data.creators.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </Field>
              {task.creatorId && creator?.style && (
                <p className="hint">风格原文：{creator.style}</p>
              )}
              {task.creatorId && (
                <fieldset className="style-choice" disabled={disabled}>
                  <legend>本次使用的达人风格</legend>
                  {offered.length > 0 ? (
                    <div className="style-chips">
                      {offered.map((t) => (
                        <label key={t.label}>
                          <input
                            type="checkbox"
                            checked={selected.some((s) => s.label === t.label)}
                            onChange={(e) => {
                              const next = selected
                                .filter((s) => offered.some((a) => a.label === s.label))
                                .map((s) => s.label);
                              void applyTags(
                                e.target.checked
                                  ? [...next, t.label]
                                  : next.filter((s) => s !== t.label),
                              );
                            }}
                          />
                          {t.label}
                          <small>
                            {t.source === "ai" ? "AI" : "手动"}
                            {creator?.style && !creator.style.includes(t.label)
                              ? " · 未见于风格原文"
                              : ""}
                          </small>
                        </label>
                      ))}
                    </div>
                  ) : (
                    <p className="hint">此达人暂无可选风格标签。</p>
                  )}
                  {(!creator || stale.length > 0 || renamed) && (
                    <p className="source-warning">
                      {!creator
                        ? "原选达人已停用，请重新选择。"
                        : stale.length
                          ? "已变更的原选风格：" +
                            stale.map((t) => t.label).join("、") +
                            "。"
                          : "达人名称已更新，请重新确认本次选择。"}
                      {creator && (
                        <button
                          onClick={() =>
                            void applyTags(
                              selected
                                .filter((s) => offered.some((a) => a.label === s.label))
                                .map((s) => s.label),
                            )
                          }
                        >
                          确认当前达人和可用风格
                        </button>
                      )}
                    </p>
                  )}
                </fieldset>
              )}
              {task.scriptId && (
                <small>更换达人或标签后可生成新稿，原稿保存在脚本库。</small>
              )}
            </>
          )}
        </div>
      ) : (
        <div className="creator-select">
          {!profile ? (
            <>
              <p className="hint">
                按商品、卖点和本次采用的对标，生成一个只存在本任务的虚拟达人，不入达人库。
              </p>
              <div className="actions">
                <button type="button" disabled={disabled} onClick={generateAi}>
                  {aiAction.pending ? "正在生成 AI 达人…" : "生成 AI 达人"}
                </button>
              </div>
            </>
          ) : (
            <>
              <fieldset className="style-choice" disabled={disabled}>
                <legend>本次使用的达人风格</legend>
                <div className="review-row">
                  <div className="grow">
                    <b>{profile.name}</b>
                    {!!profile.sourceVideoIds?.length && (
                      <p className="hint">
                        依据本任务搜索到的 {profile.sourceVideoIds.length} 条视频口播生成。
                      </p>
                    )}
                    <p className="hint">风格原文：{profile.style}</p>
                    <div className="style-chips">
                      {profile.tags.map((tag) => (
                        <label key={tag}>
                          <input
                            type="checkbox"
                            checked={selectedAiTags.includes(tag)}
                            disabled={disabled}
                            onChange={(event) => toggleAiTag(tag, event.target.checked)}
                          />
                          {tag}
                          <small>
                            AI
                            {!profile.style.includes(tag) ? " · 未见于风格原文" : ""}
                          </small>
                        </label>
                      ))}
                    </div>
                    {!selectedAiTags.length && (
                      <p className="hint">未选标签时仍会使用风格原文生成。</p>
                    )}
                  </div>
                </div>
              </fieldset>
              {profile.fallback && (
                <p className="source-warning">
                  模型这次没有给出可用的风格，已用基础风格兜底，可以编辑或重新生成。
                </p>
              )}
              <div className="actions">
                <button type="button" disabled={disabled} onClick={generateAi}>
                  {aiAction.pending ? "正在生成…" : "重新生成"}
                </button>
                {!editing && (
                  <button type="button" disabled={disabled} onClick={startEdit}>
                    编辑
                  </button>
                )}
              </div>
              {editing && (
                <div className="inline-confirm">
                  <Field label="AI 达人名称">
                    <input
                      value={draft.name}
                      maxLength={20}
                      disabled={disabled}
                      onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                    />
                  </Field>
                  <Field label="风格原文">
                    <textarea
                      rows={3}
                      value={draft.style}
                      maxLength={300}
                      disabled={disabled}
                      onChange={(e) => setDraft({ ...draft, style: e.target.value })}
                    />
                  </Field>
                  <Field label="风格标签（用、分隔）">
                    <input
                      value={draft.tags}
                      maxLength={80}
                      disabled={disabled}
                      onChange={(e) => setDraft({ ...draft, tags: e.target.value })}
                    />
                  </Field>
                  <div className="actions">
                    <button type="button" disabled={disabled} onClick={() => setEditing(false)}>
                      取消
                    </button>
                    <button type="button" disabled={disabled} onClick={saveEdit}>
                      保存修改
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
          <Problem text={aiAction.error} retry={generateAi} />
        </div>
      )}
    </>
  );
}
