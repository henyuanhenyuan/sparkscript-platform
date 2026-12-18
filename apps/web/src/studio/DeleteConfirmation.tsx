import { useEffect, useId, useRef, type ReactNode } from "react";
import "./library-deletion.css";

export function DeleteConfirmation({ title, children, busy, error, onCancel, onConfirm }: {
  title: string;
  children: ReactNode;
  busy: boolean;
  error: string;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return (
    <dialog className="library-delete-dialog" aria-labelledby={titleId} aria-describedby={descriptionId} ref={dialog}
      onCancel={(event) => { event.preventDefault(); if (!busy) onCancel(); }}>
      <h2 id={titleId}>{title}</h2>
      <p id={descriptionId}>{children}</p>
      {error && <p role="alert">{error}</p>}
      <div className="actions">
        <button type="button" autoFocus disabled={busy} onClick={onCancel}>取消</button>
        <button type="button" className="danger" disabled={busy} onClick={onConfirm}>
          {busy ? "删除中…" : "确认删除"}
        </button>
      </div>
    </dialog>
  );
}
