import { useState } from "react";
import { ArrowRight } from "lucide-react";
import { Link } from "../core/router";
import { research, nameOf, stageLabels, type Research } from "./researchApi";
import { dashboardEvidence, dashboardNext } from "./dashboardResearch";
import { Loading, Problem, Source, usePageRead } from "./shared";
import { stageHref } from "./stageAccess";
import {rankingsProgress} from "./buyinRankings";
import "./dashboardMaterials.css";

function SearchReceipts({ id }: { id: string }) {
  const report = usePageRead(id, signal => research.sourceReport(id, "benchmarks", signal));
  if (report.error) return <Problem text={report.error} retry={report.reload} />;
  if (!report.data) return <Loading />;
  return <ul>{(report.data.searches || []).slice().reverse().map((receipt, i) =>
    <li key={i}>{receipt.platform && receipt.platform + " · "}{receipt.searchUrl
      ? <Source url={receipt.searchUrl}>{receipt.query}</Source> : receipt.query}
      {" · "}{receipt.observedOn} · 返回 {receipt.candidates ?? "—"} 条</li>)}</ul>;
}

function TaskMaterials({task}: {task: Research}) {
  const [showReceipts, setShowReceipts] = useState(false);
  const evidence = dashboardEvidence(task);
  const next = dashboardNext(task);
  const queries = task.searchQueries?.length ? task.searchQueries : task.query ? [task.query] : [];
  const receipt = task.sourceReports?.benchmarks;
  const receiptCount = receipt?.searchCount ?? receipt?.searches?.length ?? 0;
  const stage = task.step === "complete" ? "script" : task.step;
  return <>
    <div className="material-task">
      <div><strong>{task.productName || "当前商品"}</strong><span>{task.category || "品类待补充"} · {stageLabels[task.step]}</span></div>
      <div><p>{next.detail}</p><Link className="source" to={stageHref(task.id, stage, new URLSearchParams())}>{next.label} <ArrowRight size={14}/></Link></div>
    </div>
    <div className="material-columns">
      <div><h3>本期商品证据</h3><p>{rankingsProgress(task)} · 有原话支持的卖点 {evidence.length} 项</p>
        {evidence.length > 0 && <details><summary>{evidence[0].label} · 查看原话与来源</summary>
          {evidence.map(e => <blockquote key={e.label}><b>{e.label}</b><p>{e.quote}</p><Source url={e.url}>{e.title || "来源视频"}</Source></blockquote>)}
        </details>}
      </div>
      <div><h3>本轮对标搜索词</h3>{queries.length
        ? <div className="material-terms">{queries.map(term=><span key={term}>{term}</span>)}</div>
        : <p>补齐商品品类和有原话支持的主卖点后，生成本轮搜索词。</p>}
        <p>本期候选 {task.benchmarks.length} 条 · 人工采用 {task.acceptedIds.length} 条 · 距目标还缺 {Math.max(0, task.candidateCount - task.benchmarks.length)} 条</p>
        {receiptCount > 0 ? <details onToggle={event => setShowReceipts(event.currentTarget.open)}>
          <summary>查看已执行搜索的 {receiptCount} 条回执</summary>
          {showReceipts && <SearchReceipts id={task.id} />}
        </details> : <small className="hint">暂无已保存的对标搜索回执。</small>}
      </div>
    </div>
  </>;
}

function SelectedResearch({id}: {id:string}) {
  const detail = usePageRead(id, signal => research.get(id, signal));
  if (detail.error) return <Problem text={detail.error} retry={detail.reload}/>;
  return detail.data ? <TaskMaterials task={detail.data}/> : <Loading/>;
}

export function DashboardMaterials() {
  const tasks = usePageRead("dashboard-material-tasks", research.list);
  const [selected, setSelected] = useState("");
  const list = tasks.data?.tasks || [];
  const id = list.find(t => t.id === selected)?.id || list[0]?.id;
  return <section className="glass sheet dashboard-materials">
    <div className="section-head"><h2>商品研究资料</h2>{list.length > 0 && <label>研究任务
      <select aria-label="选择研究任务" value={id} onChange={e=>setSelected(e.target.value)}>
        {list.map(t=><option value={t.id} key={t.id}>{nameOf(t)} · {stageLabels[t.step]}</option>)}
      </select></label>}</div>
    {tasks.error ? <Problem text={tasks.error} retry={tasks.reload}/> : !tasks.data ? <Loading/> : id
      ? <SelectedResearch key={id} id={id}/>
      : <p>还没有商品研究。新建后会在这里显示本期商品证据和对标搜索词。</p>}
  </section>;
}
