import { useRef, useState, type FormEvent } from "react";
import { v4 as uuid } from "uuid";
import {
  ArrowRight,
  Link2,
  Package,
  ScanLine,
  Search,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { Link, useRouter } from "../core/router";
import type { Session } from "../core/types";
import { research, researchPath, stageLabels, nameOf, type TaskRow } from "./researchApi";
import { api, ApiError } from "../core/api";
import { DeleteConfirmation } from "./DeleteConfirmation";
import {
  can,
  errorText,
  Empty,
  Field,
  fmtDate,
  Header,
  Loading,
  Problem,
  useAction,
  type usePageRead,
  value,
} from "./shared";

export function ResearchHome({ session, list }: {
  session: Session;
  list: ReturnType<typeof usePageRead<{ tasks: TaskRow[] }>>;
}) {
  const { navigate } = useRouter();
  const action = useAction();
  const creating = useRef(false);
  const lastSubmission = useRef<{ payload: string; id: string } | null>(null);
  const deletion = useAction();
  const [filter, setFilter] = useState("");
  const [deleting, setDeleting] = useState<TaskRow | null>(null);
  const [deleteMessage, setDeleteMessage] = useState("");
  const allowDelete = can(session, "task.delete");
  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (creating.current) return;
    creating.current = true;
    const form = new FormData(e.currentTarget);
    try {
      await action.run(async () => {
        const productUrl = value(form, "url");
        const productName = value(form, "name");
        if (!productUrl && !productName) throw new Error("请输入商品名称或商品链接。");
        const payload = {
          productUrl: productUrl || undefined,
          productName,
          category: value(form, "category"),
          sampleSize: Number(form.get("sampleSize")),
          candidateCount: Number(form.get("candidateCount")),
        };
        const signature = JSON.stringify(payload);
        if (lastSubmission.current?.payload !== signature) {
          lastSubmission.current = { payload: signature, id: uuid() };
        }
        const created = await research.create({ ...payload, requestId: lastSubmission.current.id });
        let startError = "";
        try {
          await api.post(researchPath(created.id) + "/runs", {
            action: "continue",
            revision: created.revision,
          });
        } catch (error) {
          startError = errorText(error);
        }
        navigate("/research/" + encodeURIComponent(created.id), {
          state: { createdTask: created.id, startError },
        });
        lastSubmission.current = null;
      });
    } finally {
      creating.current = false;
    }
  }
  async function remove(task: TaskRow) {
    await deletion.run(async () => {
      try {
        await research.removeRecord(task);
      } catch (error) {
        if (error instanceof ApiError && (error.status === 404 || error.status === 409)) {
          setDeleting(null);
          list.reload();
        }
        throw error;
      }
      list.updateData(({ tasks }) => ({ tasks: tasks.filter((row) => row.id !== task.id) }));
      list.reload();
      setDeleting(null);
      setDeleteMessage("已删除研究记录。");
    });
  }
  const keyword = filter.trim().toLowerCase();
  const rows = list.data?.tasks.filter((t) =>
    !keyword ||
    `${nameOf(t)} ${t.category || ""} ${t.productUrl || ""}`
      .toLowerCase()
      .includes(keyword),
  );
  return (
    <>
      <Header
        title="商品研究"
        detail="输入商品名称或商品链接，采集近三个月同链接或同名带车视频，分析百应成交金额前十，再按卖点和同品类寻找附商品链接的对标。"
      />
      {can(session, "task.write") && (
        <section className="intake glass">
          <div className="intake-art" aria-hidden="true">
            <div />
            <div />
            <div />
            <ScanLine />
          </div>
          <form onSubmit={create} className="intake-body">
            <h2>新建商品研究</h2>
            <label className="field">
              <span>商品名称</span>
              <span className="link-input">
                <Search size={18} />
                <input
                  name="name"
                  maxLength={160}
                  placeholder="输入品牌和商品名，直接搜索相关视频"
                  aria-describedby="research-product-hint"
                />
              </span>
            </label>
            <label className="field">
              <span>商品链接（选填）</span>
              <span className="link-input">
                <Link2 size={18} />
                <input
                  name="url"
                  type="url"
                  maxLength={2000}
                  placeholder="粘贴商品详情页链接"
                  pattern="https?://.+"
                  aria-describedby="research-product-hint"
                />
              </span>
            </label>
            <p className="hint" id="research-product-hint">
              商品名称和链接任选其一。只填名称也能搜索，之后可补充链接核对同款与百应榜单。
            </p>
            <details className="options">
              <summary>
                <SlidersHorizontal size={15} /> 设置品类、样本与对标数量
              </summary>
              <div className="form-grid">
                <Field label="商品品类（选填）">
                  <input name="category" maxLength={80} />
                </Field>
                <Field label="均衡样本目标（偶数）">
                  <input
                    type="number"
                    name="sampleSize"
                    min={2}
                    step={2}
                    max={200}
                    defaultValue={20}
                    required
                  />
                </Field>
                <Field label="对标候选数">
                  <input
                    type="number"
                    name="candidateCount"
                    min={1}
                    max={100}
                    defaultValue={10}
                    required
                  />
                </Field>
              </div>
            </details>
            <Problem text={action.error} />
            <button className="primary" disabled={action.pending}>
              {action.pending ? "正在开始研究…" : "创建并开始研究"}
              <ArrowRight size={16} />
            </button>
          </form>
        </section>
      )}
      <section className="glass sheet">
        <div className="section-head">
          <h2>
            研究记录{" "}
            <small>
              {keyword && rows && list.data
                ? `${rows.length} / ${list.data.tasks.length}`
                : (list.data?.tasks.length ?? "—")}
            </small>
          </h2>
          <label className="search-box">
            <Search size={16} />
            <input
              aria-label="搜索研究记录"
              placeholder="搜索商品名称、品类或商品链接"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
            {filter && (
              <button
                type="button"
                aria-label="清空搜索"
                onClick={() => setFilter("")}
              >
                ×
              </button>
            )}
          </label>
        </div>
        {deleteMessage && <p role="status" className="hint">{deleteMessage}</p>}
        {!deleting && <Problem text={deletion.error} />}
        {list.error ? (
          <Problem text={list.error} retry={list.reload} />
        ) : !rows ? (
          <Loading />
        ) : rows.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>商品</th>
                  <th>当前环节</th>
                  <th>对标目标</th>
                  <th>最近更新</th>
                  {allowDelete && <th scope="col">操作</th>}
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.id}>
                    <td>
                      <Link
                        to={"/research/" + encodeURIComponent(t.id)}
                        className="entry-link"
                      >
                        <Package size={17} />
                        <span>
                          {nameOf(t)}
                          <small>{t.category || "待补充品类"}</small>
                        </span>
                      </Link>
                    </td>
                    <td>
                      <span className="pill">{stageLabels[t.step]}</span>
                    </td>
                    <td>{t.candidateCount} 条</td>
                    <td>{fmtDate(t.updatedAt)}</td>
                    {allowDelete && (
                      <td>
                        <button type="button" className="library-delete-action" aria-label={"删除研究记录 " + nameOf(t)}
                          disabled={list.pending}
                          onClick={() => { deletion.clear(); setDeleteMessage(""); setDeleting(t); }}>
                          <Trash2 size={15} aria-hidden="true" />删除
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title={filter ? "没有匹配的研究" : "还没有商品研究"}>
            {filter
              ? "试试其他商品名或品类。"
              : "创建研究后，可以从这里继续采样、筛选和写脚本。"}
          </Empty>
        )}
      </section>
      {deleting && (
        <DeleteConfirmation title="删除这条研究记录？" busy={deletion.pending} error={deletion.error}
          onCancel={() => { deletion.clear(); setDeleting(null); }} onConfirm={() => void remove(deleting)}>
          「{nameOf(deleting)}」将从研究记录和研究总览中移除，已入库的脚本仍可在脚本库使用。
        </DeleteConfirmation>
      )}
    </>
  );
}
