import { useState } from "react";
import { Plus, Sparkles, X } from "lucide-react";
import { api } from "../core/api";
import type { CreatorRecord, CreatorStyleTag } from "../core/types";
import { Field, Problem, useAction } from "./shared";

export const profileStyles = (c: CreatorRecord): CreatorStyleTag[] =>
  c.styleTags ?? (c.tags || []).map((label) => ({ label, source: "manual" }));

export function CreatorStyles({
  creator,
  onUpdate,
}: {
  creator: CreatorRecord;
  onUpdate: (creator: CreatorRecord) => void;
}) {
  const action = useAction(),
    [text, setText] = useState("");
  const tags = profileStyles(creator),
    suggestions = creator.styleSuggestions || [];
  const base =
    "/api/creators/" + encodeURIComponent(creator.id) + "/style-tags";
  const hasStyle = Boolean(creator.style?.trim());
  async function save(tags: CreatorStyleTag[]) {
    await action.run(async () => {
      const { creator: next } = await api.put<{ creator: CreatorRecord }>(
        base,
        {
          expectedRevision: creator.revision,
          tags: tags.map(({ label, source }) => ({ label, source })),
        },
      );
      onUpdate(next);
      setText("");
    });
  }
  async function recommend() {
    await action.run(async () => {
      const { creator: next } = await api.post<{ creator: CreatorRecord }>(
        base + "/recommend",
        { expectedRevision: creator.revision },
      );
      onUpdate(next);
    });
  }
  const label = text.trim();
  return (
    <section className="profile-styles">
      <h3>可用于脚本的风格标签</h3>
      <div className="style-chips">
        {tags.length ? (
          tags.map((t) => (
            <span className="style-chip" key={t.label}>
              {t.label}
              <small>{t.source === "ai" ? "AI" : "手动"}</small>
              <button
                className="icon-button"
                disabled={action.pending}
                aria-label={"移除风格标签 " + t.label}
                onClick={() =>
                  void save(tags.filter((x) => x.label !== t.label))
                }
              >
                <X size={13} />
              </button>
            </span>
          ))
        ) : (
          <small>尚未添加风格标签。</small>
        )}
      </div>
      <form
        className="style-tag-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (label && !tags.some((t) => t.label === label) && tags.length < 20)
            void save([...tags, { label, source: "manual" }]);
        }}
      >
        <Field label="手动风格标签">
          <input
            value={text}
            maxLength={32}
            disabled={action.pending}
            onChange={(e) => setText(e.target.value)}
          />
        </Field>
        <button
          disabled={
            action.pending ||
            !label ||
            tags.length >= 20 ||
            tags.some((t) => t.label === label)
          }
        >
          <Plus size={14} />
          添加标签
        </button>
      </form>
      <div className="section-head">
        <h4>AI 建议</h4>
        <button disabled={action.pending || !hasStyle} onClick={recommend}>
          <Sparkles size={14} />
          {action.pending ? "处理中…" : "根据已保存风格推荐"}
        </button>
      </div>
      {!hasStyle && <small>先在达人档案中填写并保存创作风格。</small>}
      {suggestions.map((t) => (
        <div className="style-suggestion" key={t.label}>
          <div className="grow">
            <b>{t.label}</b>
            <small>{t.evidence}</small>
          </div>
          <button
            disabled={
              action.pending ||
              tags.length >= 20 ||
              tags.some((s) => s.label === t.label)
            }
            onClick={() => save([...tags, { label: t.label, source: "ai" }])}
          >
            {tags.some((s) => s.label === t.label) ? "已采用" : "采用建议"}
          </button>
        </div>
      ))}
      <Problem text={action.error} />
    </section>
  );
}
