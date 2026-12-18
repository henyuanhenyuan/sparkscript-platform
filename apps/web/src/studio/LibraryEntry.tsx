import { useState, type FormEvent } from "react";
import * as client from "../core/api";
import type { MemoryScope } from "../core/types";
import { Field, Problem, useAction, value } from "./shared";
import { scopeLabels, type Asset, type Library } from "./libraryData";

const lines = (s: string) =>
  s
    .split(/[\r\n]+/)
    .map((x) => x.trim())
    .filter(Boolean);
export function EntryForm({
  tab,
  asset,
  close,
  saved,
}: {
  tab: Exclude<Library, "scripts">;
  asset?: Asset;
  close: () => void;
  saved: () => void;
}) {
  const action = useAction(),
    mem = asset?.memory,
    creator = asset?.creator,
    hook = asset?.hook;
  const [scope, setScope] = useState<MemoryScope>(mem?.scope ?? "global");
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget),
      get = (key: string) => value(f, key);
    await action.run(async () => {
      if (tab === "memory") {
        const data = { title: get("title"), content: get("body") };
        if (mem)
          await client.updateMemory(mem.id, {
            ...data,
            status: mem.status,
            expectedRevision: mem.revision,
          });
        else
          await client.createMemory({
            ...data,
            scope,
            scopeValue: scope === "global" ? "" : get("scopeValue"),
          });
      } else if (tab === "creators") {
        const tags = creator?.tags ?? [...new Set(lines(get("styleTags")))];
        if (
          !creator &&
          (tags.length > 20 || tags.some((t) => Array.from(t).length > 32))
        )
          throw Error("最多可添加 20 个风格标签，每个标签不超过 32 字。");
        const data = {
          name: get("title"),
          summary: get("body"),
          style: get("style"),
          platform: get("platform"),
          category: get("category"),
          profileUrl: get("url"),
          videoUrls: lines(get("urls")),
          tags,
          followers: creator?.followers ?? null,
          notes: creator?.notes || "",
          status:
            get("status") === "archived"
              ? ("archived" as const)
              : ("active" as const),
        };
        if (creator)
          await client.updateCreator(creator.id, {
            ...data,
            expectedRevision: creator.revision,
          });
        else await client.createCreator(data);
      } else {
        const data = {
          title: get("title"),
          sourceUrl: get("url"),
          sourceProduct: get("sourceProduct"),
          openingText: get("body"),
          creator: get("creator"),
          category: get("category"),
          visualNotes: get("visual"),
          audioNotes: get("audio"),
          whyItWorks: get("why"),
          suitableFor: get("suitable"),
          openingTimeRange: hook?.openingTimeRange ?? "",
          publishedOn: hook?.publishedOn ?? "",
          unsuitableFor: get("unsuitable"),
          needs: lines(get("needs")),
          emotions: hook?.emotions ?? [],
          forms: hook?.forms ?? [],
          videoReviewed: f.has("videoReviewed"),
          audioReviewed: f.has("audioReviewed"),
          evidenceNote: hook?.evidenceNote ?? "",
          status:
            get("status") === "ready"
              ? ("ready" as const)
              : get("status") === "archived"
                ? ("archived" as const)
                : ("pending" as const),
          metrics: {
            likes: get("likes") === "" ? null : Number(get("likes")),
            comments: hook?.metrics.comments ?? null,
            shares: hook?.metrics.shares ?? null,
            salesAmount: hook?.metrics.salesAmount ?? null,
            observedOn: get("observed"),
            evidenceUrl: get("evidenceUrl"),
          },
        };
        if (hook)
          await client.updateHook(hook.id, {
            ...data,
            expectedRevision: hook.revision,
          });
        else await client.createHook(data);
      }
      saved();
    });
  }
  return (
    <form className="editor" onSubmit={submit}>
      <h3>
        {asset ? "编辑" : "新增"}
        {tab === "memory" ? "记忆" : tab === "creators" ? "达人" : "开头"}
      </h3>
      <div className="form-grid">
        <Field label={tab === "creators" ? "达人名称" : "标题"}>
          <input
            required
            name="title"
            defaultValue={asset?.title}
            maxLength={tab === "creators" ? 80 : 200}
          />
        </Field>
        {tab === "memory" && (
          <>
            <Field label="适用范围">
              <select
                value={scope}
                onChange={(e) => setScope(e.target.value as MemoryScope)}
                disabled={!!mem}
              >
                {Object.entries(scopeLabels).map(([s, label]) => (
                  <option key={s} value={s}>
                    {label}
                  </option>
                ))}
              </select>
            </Field>
            {scope !== "global" && (
              <Field label={scope === "product" ? "商品名称" : "达人名称"}>
                <input
                  name="scopeValue"
                  required
                  defaultValue={mem?.scopeValue}
                  disabled={!!mem}
                />
              </Field>
            )}
          </>
        )}
        {tab !== "memory" && (
          <>
            <Field
              label={tab === "creators" ? "达人主页（选填）" : "原视频链接"}
            >
              <input
                name="url"
                type="url"
                pattern="https?://.+"
                required={tab === "hooks"}
                defaultValue={creator?.profileUrl || hook?.sourceUrl}
              />
            </Field>
            <Field label="品类">
              <input
                name="category"
                defaultValue={creator?.category || hook?.category}
              />
            </Field>
          </>
        )}
        {tab === "creators" && (
          <>
            <Field label="平台">
              <input name="platform" defaultValue={creator?.platform} />
            </Field>
            <Field label="创作风格" wide>
              <input name="style" defaultValue={creator?.style} />
            </Field>
            {!creator && (
              <Field label="手动风格标签（每行一个）" wide>
                <textarea
                  name="styleTags"
                  rows={3}
                  placeholder="最多 20 个，每个 32 字以内"
                />
              </Field>
            )}
            <Field label="代表视频（每行一个链接）" wide>
              <textarea
                name="urls"
                defaultValue={creator?.videoUrls.join("\n")}
              />
            </Field>
          </>
        )}
        {tab === "hooks" && (
          <>
            <Field label="来源商品">
              <input
                required
                name="sourceProduct"
                defaultValue={hook?.sourceProduct}
              />
            </Field>
            <Field label="创作者">
              <input name="creator" defaultValue={hook?.creator} />
            </Field>
          </>
        )}
        <Field
          label={
            tab === "memory"
              ? "记忆内容"
              : tab === "creators"
                ? "达人简介"
                : "开头原句"
          }
          wide
        >
          <textarea
            name="body"
            rows={4}
            required={tab === "memory"}
            defaultValue={mem?.content || creator?.summary || hook?.openingText}
          />
        </Field>
        {tab === "hooks" && (
          <>
            <Field label="画面描述">
              <textarea name="visual" defaultValue={hook?.visualNotes} />
            </Field>
            <Field label="声音描述">
              <textarea name="audio" defaultValue={hook?.audioNotes} />
            </Field>
            <Field label="有效原因">
              <textarea name="why" defaultValue={hook?.whyItWorks} />
            </Field>
            <Field label="适用场景">
              <textarea name="suitable" defaultValue={hook?.suitableFor} />
            </Field>
            <Field label="不适用场景">
              <textarea name="unsuitable" defaultValue={hook?.unsuitableFor} />
            </Field>
            <Field label="受众需求（每行一个）">
              <textarea name="needs" defaultValue={hook?.needs.join("\n")} />
            </Field>
            <Field label="点赞数（未知可留空）">
              <input
                name="likes"
                type="number"
                min={0}
                step={1}
                defaultValue={hook?.metrics.likes ?? ""}
              />
            </Field>
            <Field label="采集日期">
              <input
                name="observed"
                type="date"
                defaultValue={hook?.metrics.observedOn}
              />
            </Field>
            <Field label="表现数据来源链接">
              <input
                name="evidenceUrl"
                type="url"
                pattern="https?://.+"
                defaultValue={hook?.metrics.evidenceUrl}
              />
            </Field>
            <Field label="拆解状态">
              <select name="status" defaultValue={hook?.status || "pending"}>
                <option value="pending">待拆解</option>
                <option value="ready">已拆解，可用于脚本生成</option>
                <option value="archived">已归档</option>
              </select>
            </Field>
            <label className="checkline">
              <input
                name="videoReviewed"
                type="checkbox"
                defaultChecked={hook?.videoReviewed}
              />
              已核看画面
            </label>
            <label className="checkline">
              <input
                name="audioReviewed"
                type="checkbox"
                defaultChecked={hook?.audioReviewed}
              />
              已核听声音
            </label>
          </>
        )}
        {tab === "creators" && (
          <Field label="档案状态">
            <select name="status" defaultValue={creator?.status || "active"}>
              <option value="active">使用中</option>
              <option value="archived">已归档</option>
            </select>
          </Field>
        )}
      </div>
      <Problem text={action.error} />
      <div className="actions">
        <button className="primary" disabled={action.pending}>
          保存
        </button>
        <button type="button" onClick={close} disabled={action.pending}>
          取消
        </button>
      </div>
    </form>
  );
}
