import { lazy } from "react";
import {
  ArrowRight,
  CalendarDays,
  Clapperboard,
  FileText,
  FolderSearch,
  Plus,
  ThumbsUp,
} from "lucide-react";
import { Link } from "../core/router";
import type { Session } from "../core/types";
import { formats, stageLabels, type Step } from "./researchApi";
import { DashboardMaterials } from "./DashboardMaterials";
import { DashboardChart } from "./DashboardChart";
import {
  can,
  Empty,
  fmtDate,
  Header,
  Loading,
  number,
  Problem,
  type LoadResult,
} from "./shared";

const Trend = lazy(() => import("./TrendChart"));
const Formats = lazy(() => import("./FormatChart"));
export type TrendRow = { date: string; tasks: number; scripts: number };
export type DashboardData = {
  days: number;
  from: string;
  to: string;
  totals: {
    tasks: number;
    videos: number;
    highLikes: number;
    sampled: number;
    accepted: number;
    scripts: number;
    reviewed: number;
  };
  formats: Record<string, number>;
  stages: Partial<Record<Step, number>>;
  trend: TrendRow[];
  recent: {
    id: string;
    productName: string;
    productUrl: string;
    step: Step;
    flow?: { status?: string; waitReason?: string | null; reason?: string };
    updatedAt: string;
  }[];
};

export function Dashboard({ session, days, onChangePeriod, result: r }: {
  session: Session;
  days: number;
  onChangePeriod: (days: number) => void;
  result: LoadResult<DashboardData>;
}) {
  const d = r.data,
    stats = d?.totals;
  const metrics = [
    {
      label: "商品研究",
      value: stats?.tasks,
      icon: FolderSearch,
      unit: "项",
      note: "按商品任务统计",
    },
    {
      label: "有效带货视频",
      value: stats?.videos,
      icon: Clapperboard,
      unit: "条",
      note: "已选入均衡样本 " + number(stats?.sampled) + " 条",
    },
    {
      label: "高赞视频",
      value: stats?.highLikes,
      icon: ThumbsUp,
      unit: "条",
      note: "全量已核验视频中点赞 ≥ 5,000",
    },
    {
      label: "已入库脚本",
      value: stats?.scripts,
      icon: FileText,
      unit: "份",
      note: "人工保留对标 " + number(stats?.accepted) + " 条",
    },
  ];
  return (
    <>
      <Header
        title="研究总览"
        detail={
          d ? d.from + " — " + d.to + " · 上海时间" : "团队商品研究与脚本产出"
        }
        action={
          <div className="actions">
            <label className="period">
              <CalendarDays size={16} />
              <select
                aria-label="看板统计范围"
                value={days}
                onChange={(e) => onChangePeriod(Number(e.target.value))}
              >
                {[7, 30, 90].map((n) => (
                  <option key={n} value={n}>
                    近 {n} 天
                  </option>
                ))}
              </select>
            </label>
            {can(session, "task.write") && (
              <Link className="primary button" to="/research">
                <Plus size={16} />
                新建研究
              </Link>
            )}
          </div>
        }
      />
      <Problem text={r.error} retry={r.reload} />
      {d && d.days !== days && (
        <p className="hint" role="status">
          {r.pending ? "正在更新统计。" : ""}当前显示近 {d.days} 天的数据。
        </p>
      )}
      {!d && !r.error && <Loading />}
      {d && (
          <section className="metrics-band glass" aria-label="研究指标">
            {metrics.map((m) => (
              <article key={m.label}>
                <div className="metric-name">
                  <m.icon size={16} />
                  {m.label}
                </div>
                <div className="metric-count">
                  {number(m.value)}
                  <small>{m.unit}</small>
                </div>
                <span>{m.note}</span>
              </article>
            ))}
          </section>
      )}
      <DashboardMaterials />
      {d && (
        <>
          <div className="dash-pair">
            <section className="glass sheet">
              <div className="section-head">
                <h2>研究与脚本趋势</h2>
                <div className="chart-key">
                  <i />
                  新建研究
                  <i />
                  入库脚本
                </div>
              </div>
              <DashboardChart className="trend-chart">
                <Trend rows={d.trend} />
              </DashboardChart>
              <details className="disclosure">
                <summary>按日查看数据</summary>
                <div className="trend-table table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>日期</th>
                        <th>新建研究</th>
                        <th>入库脚本</th>
                      </tr>
                    </thead>
                    <tbody>
                      {d.trend.map((row) => (
                        <tr key={row.date}>
                          <td>{row.date}</td>
                          <td>{row.tasks}</td>
                          <td>{row.scripts}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            </section>
            <section className="glass sheet">
              <div className="section-head">
                <h2>视频形式分布</h2>
                <small>条</small>
              </div>
              <DashboardChart className="format-chart" fallback={<dl>{formats.map(format =>
                <div key={format}><dt>{format}</dt><dd>{number(d.formats[format])} 条</dd></div>)}</dl>}>
                <Formats counts={d.formats} />
              </DashboardChart>
              <p className="chart-caption">各研究中已核验的带货视频</p>
            </section>
          </div>
          <section className="glass sheet">
            <div className="section-head">
              <h2>任务分布</h2>
              <small>已完成人工筛选 {number(stats?.reviewed)} 项</small>
            </div>
            <div className="stage-counts">
              {Object.entries(stageLabels)
                .sort(([a], [b]) => stageOrder(a) - stageOrder(b))
                .map(([k, label]) => (
                  <div key={k}>
                    <span>{label}</span>
                    <b>{number(d.stages[k as Step] ?? 0)}</b>
                  </div>
                ))}
            </div>
          </section>
          {d.recent.some((t) => t.flow?.status === "waiting" && t.step !== "complete") && (
            <section className="glass sheet">
              <div className="section-head">
                <h2>最近待处理研究</h2>
                <small>按当前阻塞原因继续，更多任务在商品研究</small>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>商品</th>
                      <th>当前环节</th>
                      <th>等待原因</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.recent
                      .filter((t) => t.flow?.status === "waiting" && t.step !== "complete")
                      .map((t) => (
                        <tr key={t.id}>
                          <td><strong>{t.productName || t.productUrl}</strong></td>
                          <td><span className="pill">{stageLabels[t.step]}</span></td>
                          <td>{t.flow?.reason || "等待人工处理"}</td>
                          <td>
                            <Link to={"/research/" + encodeURIComponent(t.id) + "?stage=" + (t.step === "complete" ? "script" : t.step)}>
                              继续处理
                            </Link>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
          <section className="glass sheet">
            <div className="section-head">
              <h2>最近研究</h2>
              <Link className="source" to="/research">
                全部研究
                <ArrowRight size={14} />
              </Link>
            </div>
            {d.recent.length ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>商品</th>
                      <th>当前环节</th>
                      <th>最近更新</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.recent.map((t) => (
                      <tr key={t.id}>
                        <td>
                          <strong>{t.productName || t.productUrl}</strong>
                        </td>
                        <td>
                          <span className="pill">{stageLabels[t.step]}</span>
                        </td>
                        <td>{fmtDate(t.updatedAt)}</td>
                        <td>
                          <Link to={"/research/" + encodeURIComponent(t.id)}>
                            {t.step === "complete" ? "查看成果" : "继续处理"}
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="此时段还没有研究记录">
                {can(session, "task.write") ? (
                  <Link to="/research">从商品链接创建第一项研究</Link>
                ) : (
                  "可调整看板的统计范围。"
                )}
              </Empty>
            )}
          </section>
        </>
      )}
    </>
  );
}
const stageOrder = (step: string) =>
  [
    "discovery",
    "buyin",
    "analysis",
    "benchmarks",
    "script",
    "complete",
  ].indexOf(step);
