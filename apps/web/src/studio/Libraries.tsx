import { useMemo, useState } from "react";
import {
  Archive,
  ArrowRight,
  BookOpen,
  ChevronDown,
  Database,
  FileText,
  Pencil,
  Plus,
  Search,
} from "lucide-react";
import * as client from "../core/api";
import type { MemoryRecord, Session } from "../core/types";
import { Link } from "../core/router";
import {
  can,
  Empty,
  Header,
  Loading,
  Problem,
  Source,
  useAction,
  useLoad,
  type LoadResult,
} from "./shared";
import { libraries, type Asset, type Library } from "./libraryData";
import { EntryForm } from "./LibraryEntry";
import { useLibraryDeletion } from "./LibraryDeletion";
import { CreatorStyles, profileStyles } from "./CreatorStyles";

function SemanticSearch({
  tab,
  query,
  editScripts,
}: {
  tab: Library;
  query: string;
  editScripts: boolean;
}) {
  const result = useLoad(tab + query, (signal) =>
    client.getKnowledge({ q: query, kind: libraries[tab].kind, limit: 15 }, signal),
  );
  if (result.error)
    return <Problem text={result.error} retry={result.reload} />;
  if (!result.data) return <Loading />;
  return (
    <div className="asset-list">
      {result.data.results.length ? (
        result.data.results.map((r) => (
          <details className="asset" key={r.id}>
            <summary>
              <span className="grow">
                <strong>{r.title}</strong>
                <small>
                  {r.hybridScore == null
                    ? `向量相似度 ${r.score?.toFixed(3) ?? "—"}`
                    : `混合相关度 ${r.hybridScore.toFixed(3)}`}
                </small>
              </span>
              <ChevronDown size={16} />
            </summary>
            <p className="verbatim">{r.content}</p>
            {tab === "scripts" && (
              <div className="actions">
                <Link
                  to={"/knowledge/scripts/" + encodeURIComponent(r.sourceId)}
                >
                  打开脚本
                </Link>
                {editScripts && (
                  <Link
                    to={
                      "/knowledge/scripts/" +
                      encodeURIComponent(r.sourceId) +
                      "/edit"
                    }
                  >
                    编辑脚本
                  </Link>
                )}
              </div>
            )}
          </details>
        ))
      ) : result.data.indexed === 0 ? (
        <Empty title="知识索引正在建立">
          请稍后重试语义检索，或在记忆设置中查看索引状态。
        </Empty>
      ) : (
        <Empty title="没有检索到已索引的资料">
          尝试调整关键词，或在记忆设置中更新索引。
        </Empty>
      )}
    </div>
  );
}

export function LibraryPage({
  tab,
  session,
  settings = false,
  archived,
  onArchiveChange,
  result,
}: {
  tab: Library;
  session: Session;
  settings?: boolean;
  archived: boolean;
  onArchiveChange: (archived: boolean) => void;
  result: LoadResult<Asset[]>;
}) {
  const [query, setQuery] = useState(""),
    [semantic, setSemantic] = useState(""),
    [edit, setEdit] = useState<string | null>(null);
  const [indexNote, setIndexNote] = useState("");
  const action = useAction(),
    info = libraries[tab];
  const write = can(session, tab === "scripts" ? "script.create" : info.kind + ".write");
  const editScripts = tab === "scripts" && can(session, "script.create");
  const canSearchSemantically = !archived && can(session, "knowledge.read");
  const needle = query.toLowerCase();
  const rows = useMemo(() => {
    if (!needle) return result.data;
    return result.data?.filter((asset) =>
      (asset.title + " " + asset.subtitle + " " + asset.body).toLowerCase().includes(needle),
    );
  }, [result.data, needle]);
  const deletion = useLibraryDeletion(
    tab,
    rows,
    JSON.stringify([tab, archived, query, semantic]),
    () => {
      setEdit(null);
      result.reload();
    },
  );
  const allowDelete = can(session, "library.delete") && !semantic;
  async function changeMemory(m: MemoryRecord) {
    await action.run(async () => {
      await client.updateMemory(m.id, {
        title: m.title,
        content: m.content,
        status: m.status === "active" ? "archived" : "active",
        expectedRevision: m.revision,
      });
      result.reload();
    });
  }
  return (
    <>
      <Header
        title={settings ? "记忆设置" : info.title}
        detail={
          settings ? "维护记忆的适用范围、归档状态与知识索引。" : info.detail
        }
        action={
          editScripts ? (
            <Link className="button primary" to="/knowledge/scripts/new">
              <Plus size={16} />
              新建脚本
            </Link>
          ) : (
            tab !== "scripts" &&
            write && (
              <button className="primary" onClick={() => setEdit("new")}>
                <Plus size={16} />
                新增
                {tab === "memory"
                  ? "记忆"
                  : tab === "creators"
                    ? "达人"
                    : "开头"}
              </button>
            )
          )
        }
      />
      {settings && can(session, "knowledge.manage") && (
        <div className="index-box glass">
          <Database size={21} />
          <span>知识库向量索引</span>
          <button
            disabled={action.pending}
            onClick={() =>
              action.run(async () => {
                const r = await client.reindexKnowledge();
                setIndexNote(
                  "已处理 " +
                    r.documents +
                    " 份资料，更新 " +
                    r.embedded +
                    " 个向量。",
                );
              })
            }
          >
            重建索引
          </button>
          {indexNote && <small role="status">{indexNote}</small>}
        </div>
      )}
      <section className="glass sheet">
        <div className="section-head">
          <h2>
            {settings ? "记忆条目" : "资料列表"}{" "}
            <small>{result.data?.length ?? "—"}</small>
          </h2>
          {tab !== "scripts" && (
            <select
              aria-label="归档状态"
              value={archived ? "archived" : "active"}
              onChange={(e) => {
                onArchiveChange(e.target.value === "archived");
                setSemantic("");
                setEdit(null);
              }}
            >
              <option value="active">当前资料</option>
              <option value="archived">已归档</option>
            </select>
          )}
        </div>
        <form
          className="search-controls"
          onSubmit={(e) => {
            e.preventDefault();
            if (canSearchSemantically && query.trim())
              setSemantic(query.trim());
          }}
        >
          <label className="search-box">
            <Search size={16} />
            <input
              aria-label="搜索资料"
              value={query}
              placeholder="输入关键词或描述需求"
              onChange={(e) => {
                setQuery(e.target.value);
                setSemantic("");
              }}
            />
          </label>
          {canSearchSemantically && (
            <button type="submit" disabled={!query.trim()}>
              语义检索
            </button>
          )}
          {semantic && (
            <button type="button" onClick={() => setSemantic("")}>
              返回关键词结果
            </button>
          )}
        </form>
        {allowDelete && deletion.toolbar}
        <Problem text={action.error} />
        {edit && tab !== "scripts" && (
          <EntryForm
            key={edit}
            tab={tab}
            asset={result.data?.find((a) => a.id === edit)}
            close={() => setEdit(null)}
            saved={() => {
              setEdit(null);
              result.reload();
            }}
          />
        )}
        {semantic ? (
          <SemanticSearch
            tab={tab}
            query={semantic}
            editScripts={editScripts}
          />
        ) : result.error ? (
          <Problem text={result.error} retry={result.reload} />
        ) : !rows ? (
          <Loading />
        ) : !rows.length ? (
          <Empty title={query ? "没有匹配的资料" : "暂无资料"}>
            {tab === "scripts"
              ? "可手动新建脚本，也可以在研究完成后生成。"
              : "可通过新增条目维护此库。"}{" "}
          </Empty>
        ) : (
          <div className="asset-list">
            {rows.map((a) =>
              a.href ? (
                <div key={a.id} className="library-script-row">
                  {allowDelete && deletion.checkbox(a)}
                  <Link className="script-link" to={a.href}>
                    <FileText size={19} />
                    <span className="grow">
                      <strong>{a.title}</strong>
                      <small>{a.subtitle}</small>
                    </span>
                    <span className="pill">{a.meta}</span>
                    <ArrowRight size={16} />
                  </Link>
                  {editScripts && (
                    <Link className="button" to={a.href + "/edit"}>
                      <Pencil size={14} />
                      编辑
                    </Link>
                  )}
                  {allowDelete && deletion.deleteButton(a)}
                </div>
              ) : (
                <div className="library-record-row" key={a.id}>
                  {allowDelete && deletion.checkbox(a)}
                  <details className="asset">
                    <summary>
                      <BookOpen size={17} />
                      <span className="grow">
                        <strong>{a.title}</strong>
                        <small>{a.subtitle}</small>
                      </span>
                      <span className="meta">{a.meta}</span>
                      <ChevronDown size={15} />
                    </summary>
                    <p className="verbatim">{a.body || "暂无补充描述"}</p>
                    <div className="actions">
                      {a.urls?.map((url, i) => (
                        <Source key={i} url={url}>
                          {i === 0 ? "原始来源" : "代表视频 " + i}
                        </Source>
                      ))}
                      {write && (
                        <button onClick={() => setEdit(a.id)}>
                          <Pencil size={14} />
                          编辑
                        </button>
                      )}
                      {write && a.memory && (
                        <button
                          disabled={action.pending}
                          onClick={() => changeMemory(a.memory!)}
                        >
                          <Archive size={14} />
                          {archived ? "恢复" : "归档"}
                        </button>
                      )}
                    </div>
                    {write && a.creator && (
                      <CreatorStyles
                        creator={a.creator}
                        onUpdate={(creator) =>
                          result.updateData((rows) =>
                            rows.map((old) =>
                              old.id === creator.id
                                ? {
                                    ...old,
                                    creator,
                                    revision: creator.revision,
                                    meta: profileStyles(creator)
                                      .map((t) => t.label)
                                      .join(" · "),
                                  }
                                : old,
                            ),
                          )
                        }
                      />
                    )}
                  </details>
                  {allowDelete && deletion.deleteButton(a)}
                </div>
              ),
            )}
          </div>
        )}
      </section>
    </>
  );
}
