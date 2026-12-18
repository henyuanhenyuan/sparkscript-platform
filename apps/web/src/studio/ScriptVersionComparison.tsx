import { Fragment, useMemo, useState } from "react";
import type { ScriptRecord, Version } from "../core/types";
import { fmtDate } from "./shared";
import { compareVersions, savedVersions } from "./versionDiff";

type Props = { script: ScriptRecord; versions: Version[] };

function VersionChanges({ script, versions }: Props) {
  const snapshots = useMemo(() => savedVersions(versions, script), [versions, script]);
  const [selected, setSelected] = useState(snapshots[0].number);
  const index = Math.max(0, snapshots.findIndex(v => v.number === selected));
  const after = snapshots[index];
  const before = snapshots[index + 1];
  if (!before) return <p className="hint">当前仅有一份可见的已保存版本。</p>;
  const adjacent = before.number + 1 === after.number;
  const changes = adjacent ? compareVersions(before, after) : null;
  return <>
    <label className="field">对照版本
      <select value={after.number} onChange={event => setSelected(Number(event.target.value))}>
        {snapshots.slice(0, -1).map((version, i) => <option key={version.number} value={version.number}>
          版本 {snapshots[i + 1].number} → 版本 {version.number}
        </option>)}
      </select>
    </label>
    <p className="hint">{[after.authorName, fmtDate(after.createdAt), after.summary].filter(Boolean).join(" · ")}</p>
    {!adjacent ? <p>两个版本之间缺少已保存的快照，无法逐版对照。</p>
      : !changes ? <p>历史快照缺少完整的段落编号、口播或画面，无法逐段对照。</p>
      : !changes.length ? <p>这两版的口播和画面相同。</p>
      : changes.map(change => <article className="segment" key={change.id}>
        <span className="hint">{{ added: "新增", removed: "移除", changed: "修改" }[change.kind]}</span>
        <div><h3>{change.label}</h3>
          <dl>{change.fields.map(entry => <Fragment key={entry.field}>
            {entry.before !== undefined && <>
              <dt className="hint">版本 {before.number} · {entry.field === "speech" ? "口播" : "画面"}</dt>
              <dd className="verbatim">{entry.before || "（空）"}</dd>
            </>}
            {entry.after !== undefined && <>
              <dt className="hint">版本 {after.number} · {entry.field === "speech" ? "口播" : "画面"}</dt>
              <dd className="verbatim">{entry.after || "（空）"}</dd>
            </>}
          </Fragment>)}</dl>
        </div>
      </article>)}
  </>;
}

export function ScriptVersionComparison(props: Props) {
  const [open, setOpen] = useState(false);
  return <details className="glass sheet" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>版本对照</summary>
    {open && <VersionChanges {...props} />}
  </details>;
}
