import { useEffect, useRef, useState } from "react";
import { Trash2 } from "lucide-react";
import { api, ApiError } from "../core/api";
import { libraries, type Asset, type Library } from "./libraryData";
import { DeleteConfirmation } from "./DeleteConfirmation";

type Target = Pick<Asset, "id" | "title" | "revision">;

export function useLibraryDeletion(tab: Library, rows: Asset[] | undefined, scopeKey: string, onDeleted: () => void) {
  const [selected, setSelected] = useState<{scope: string; ids: string[]}>({scope: "", ids: []});
  const [pending, setPending] = useState<{scope: string; items: Target[]} | null>(null);
  const [message, setMessage] = useState<{scope: string; text: string; conflict?: boolean} | null>(null);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [error, setError] = useState("");
  const allRef = useRef<HTMLInputElement>(null);
  const selectedIds = new Set(selected.scope === scopeKey ? selected.ids : []);
  const visible = rows ?? [];
  const picked = selectedIds.size ? visible.filter(asset => selectedIds.has(asset.id)) : [];
  const allChecked = visible.length > 0 && picked.length === visible.length;
  useEffect(() => {
    if (allRef.current) allRef.current.indeterminate = picked.length > 0 && !allChecked;
  }, [picked.length, allChecked]);
  const prepare = (items: Target[]) => {
    setError(""); setMessage(null); setPending({scope: scopeKey, items});
  };
  const submit = async () => {
    if (!pending || busyRef.current || pending.scope !== scopeKey) return;
    busyRef.current = true;
    setBusy(true);
    try {
      const result = await api.post<{deleted: number}>("/api/libraries/" + tab + "/delete", {
        items: pending.items.map(({id, revision}) => ({id, revision})),
      });
      setSelected({scope: scopeKey, ids: []}); setPending(null);
      setMessage({scope: scopeKey, text: "已删除 " + result.deleted + " 条资料。"}); onDeleted();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setSelected({scope: scopeKey, ids: []});
        setPending(null);
        setMessage({scope: scopeKey, text: err.message, conflict: true});
        onDeleted();
      } else {
        setError(err instanceof Error ? err.message : "删除失败，请重试。");
      }
    } finally { busyRef.current = false; setBusy(false); }
  };
  return {
    toolbar: <>
      {visible.length > 0 && <div className="library-selection">
        <label><input ref={allRef} type="checkbox" checked={allChecked} onChange={() =>
          setSelected({scope: scopeKey, ids: allChecked ? [] : visible.map(row => row.id)})} />全选当前结果</label>
        <button type="button" className="library-delete-action" disabled={!picked.length || busy}
          onClick={() => prepare(picked)}><Trash2 size={15}/>删除所选{picked.length ? "（" + picked.length + "）" : ""}</button>
      </div>}
      {message?.scope === scopeKey && <p role={message.conflict ? "alert" : "status"} className="hint">{message.text}</p>}
      {pending?.scope === scopeKey && <DeleteConfirmation title={`从${libraries[tab].title}删除${pending.items.length}条资料？`}
        busy={busy} error={error} onCancel={() => setPending(null)} onConfirm={() => void submit()}>
        {pending.items.length === 1 ? "《" + pending.items[0].title + "》" : "选中的资料"}将从库中和检索结果中移除。
        {tab === "scripts" && "脚本的历史版本和审核记录也将删除。"}此操作无法撤销。
      </DeleteConfirmation>}
    </>,
    checkbox: (asset: Asset) => <input className="library-item-check" type="checkbox" aria-label={"选择 " + asset.title}
      checked={selectedIds.has(asset.id)} onChange={event => {
        const next = new Set(selectedIds);
        if (event.target.checked) next.add(asset.id); else next.delete(asset.id);
        setSelected({scope: scopeKey, ids: [...next]});
      }} />,
    deleteButton: (asset: Asset) => <button className="library-delete-action" type="button" disabled={busy}
      aria-label={"删除 " + asset.title} onClick={() => prepare([asset])}><Trash2 size={15}/>删除</button>,
  };
}
