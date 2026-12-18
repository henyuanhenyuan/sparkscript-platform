import { useEffect, useRef, useState, type FormEvent } from "react";
import { ChevronRight, RefreshCw, Upload } from "lucide-react";
import {
  research,
  type Research,
  type SourceStage,
  type Video,
} from "./researchApi";
import { Field, fmtDate, number, Problem, Source, value } from "./shared";
import { ProductCards } from "./ProductCards";
import { matchLabel } from "./videoMatch";
import { rankingNames, type RankingMetric } from "./buyinRankings";

export function VideoList({
  videos,
  gmv = false,
}: {
  videos: Video[];
  gmv?: boolean;
}) {
  return (
    <div className="video-list">
      {videos.map((v, i) => (
        <details key={v.id} className="video-row">
          <summary>
            <span className="rank">{String(i + 1).padStart(2, "0")}</span>
            <span className="grow">
              <strong>{v.title}</strong>
              <small>
                {[
                  v.platform,
                  matchLabel(v.matchType),
                  v.format,
                  fmtDate(v.publishedAt) === "—" ? "" : fmtDate(v.publishedAt),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </small>
            </span>
            <b className="metric">
              {gmv ? "¥" + number(v.gmv) : number(v.likes) + " 赞"}
            </b>
            <ChevronRight size={16} />
          </summary>
          <div className="video-body">
            {gmv &&
              (v.gmvMetric || v.sourceUnit || v.periodStart || v.periodEnd) && (
                <p className="hint">
                  {[
                    v.gmvMetric && "来源指标 · " + v.gmvMetric,
                    v.sourceUnit && "原始单位 · " + v.sourceUnit,
                    (v.periodStart || v.periodEnd) &&
                      "统计期 · " +
                        (v.periodStart || "起日未提供") +
                        " 至 " +
                        (v.periodEnd || "止日未提供"),
                  ]
                    .filter(Boolean)
                    .join("　")}
                </p>
              )}
            <div className="actions">
              <Source url={v.url}>打开视频</Source>
              <Source url={v.productUrl}>商品链接</Source>
              <Source url={v.sourceUrl}>数据来源</Source>
            </div>
            {(v.matchReason || v.similarityEvidence) && (
              <p className="hint">
                匹配依据 · {v.matchReason || v.similarityEvidence}
              </p>
            )}
            <ProductCards
              cards={v.productCards}
              checked={v.cardChecked}
              platform={v.platform}
              videoUrl={v.url}
            />
            {v.transcript && (
              <>
                <h4>视频口播原文</h4>
                <p className="verbatim">{v.transcript}</p>
              </>
            )}
          </div>
        </details>
      ))}
    </div>
  );
}

export type Save = (work: () => Promise<Research>) => Promise<void>;
export function ImportPanel({
  stage,
  task,
  save,
  busy,
  available,
  collectReady = true,
  preferImport = false,
  board,
  collect,
}: {
  stage: SourceStage;
  task: Research;
  save: Save;
  busy: boolean;
  available: boolean;
  collectReady?: boolean;
  preferImport?: boolean;
  board?: RankingMetric;
  collect?: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  useEffect(() => {
    if (expanded && stage === "buyin") {
      formRef.current?.scrollIntoView({ block: "nearest" });
      formRef.current
        ?.querySelector<HTMLInputElement>('input[name="sourceUrl"]')
        ?.focus({ preventScroll: true });
    }
  }, [expanded, stage]);
  const [input, setInput] = useState("");
  const [err, setErr] = useState("");
  const [method, setMethod] = useState(stage === "buyin" ? "report" : "json");
  const gmvFile = stage === "buyin" && board === "gmv" && method === "report";
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy || !available) return;
    setErr("");
    const form = new FormData(e.currentTarget);
    const sourceUrl = value(form, "sourceUrl");
    const rankingMetric = stage === "buyin" ? value(form, "rankingMetric") : "";
    if (!rankingMetric) form.delete("rankingMetric");
    if (stage === "buyin" && method === "report") {
      const file = form.get("file");
      if (
        !(file instanceof File) ||
        !file.size ||
        file.size > 6 * 1024 * 1024
      ) {
        setErr("请选择不超过 6 MiB 的非空 CSV 或 XLSX 报告。");
        return;
      }
      form.set("revision", String(task.revision));
      if (!String(form.get("confirmedProductUrl") || "").trim()) {
        form.delete("confirmedProductUrl");
      }
      await save(() => research.importBuyinFile(task, form));
      return;
    }
    let rows: unknown;
    try {
      const parsed = JSON.parse(input);
      rows = Array.isArray(parsed) ? parsed : parsed?.rows;
      if (!Array.isArray(rows) || !rows.length) throw Error();
    } catch {
      setErr("请提供非空 JSON 数组，或含 rows 数组的 JSON 对象。");
      return;
    }
    const productUrl = (
      board === "settlement" ? task.resolvedProductUrl || task.productUrl : task.productUrl
    ).trim();
    await save(() =>
      research.act(task, "import/" + stage, {
        sourceUrl,
        rows,
        ...(productUrl ? { productUrl } : {}),
        ...(rankingMetric ? { rankingMetric } : {}),
        ...(stage === "benchmarks"
          ? { query: value(form, "query") || task.query }
          : {}),
      }),
    );
  }
  return (
    <div>
      <div className="actions">
        {collect && <button
          type="button"
          disabled={busy || !available || !collectReady}
          className={board && collectReady && !preferImport ? "primary" : undefined}
          onClick={collect}
        >
          <RefreshCw size={15} />
          {busy
            ? "处理中…"
            : stage === "buyin"
              ? board
                ? "读取本榜"
                : "自动读取百应排名"
              : "搜索视频"}
        </button>}
        <button
          type="button"
          className={preferImport ? "primary" : undefined}
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
          disabled={busy || !available}
        >
          <Upload size={15} />
          {board
            ? "导入" + rankingNames[board]
            : stage === "buyin"
              ? "导入百应报告"
              : "导入来源数据"}
        </button>
      </div>
      {expanded && (
        <form ref={formRef} className="editor" onSubmit={submit}>
          <h3>{gmvFile ? "上传百应或电商罗盘的 GMV 报告" : stage === "buyin" ? "上传该商品百应导出" : "导入授权数据"}</h3>
          {stage === "benchmarks" && (
            <Field label="本批实际搜索词">
              <select name="query" key={task.query} defaultValue={task.query}>
                {(task.searchQueries ?? [task.query]).map((q) => (
                  <option key={q}>{q}</option>
                ))}
              </select>
            </Field>
          )}
          <Field
            label={
              gmvFile ? "官方成交报告链接" : stage === "buyin" ? "巨量百应报告链接" : "搜索页或导出报告链接"
            }
          >
            <input
              type="url"
              name="sourceUrl"
              required
              pattern="https?://.+"
              placeholder="https://"
            />
          </Field>
          {board && <input type="hidden" name="rankingMetric" value={board} />}
          {stage === "buyin" && !board && (
            <Field label="报告排序指标">
              <select name="rankingMetric" defaultValue="">
                <option value="">按报告列识别</option>
                <option value="settlement">近30天结算金额降序</option>
                <option value="gmv">精确成交 GMV 降序</option>
              </select>
            </Field>
          )}
          {stage === "buyin" && (
            <Field label="导入格式">
              <select
                value={method}
                onChange={(e) => {
                  setMethod(e.target.value);
                  setErr("");
                }}
              >
                <option value="report">{board === "gmv" ? "官方导出文件（CSV / XLSX）" : "百应导出文件（CSV / XLSX）"}</option>
                <option value="json">JSON 记录</option>
              </select>
            </Field>
          )}
          {stage === "buyin" && method === "report" ? (
            <>
              <Field label={gmvFile ? "官方导出报告" : "百应导出报告"}>
                <input type="file" name="file" required accept=".csv,.xlsx" />
              </Field>
              <label className="checkline">
                <input
                  type="checkbox"
                  name="confirmedProductUrl"
                  value={task.resolvedProductUrl || task.productUrl}
                />
                {gmvFile ? "已核对本报告覆盖当前商品全部短视频的成交金额排名" : "已在百应核对，本导出属于当前商品"}
              </label>
              <p className="hint">
                {board === "settlement"
                  ? "保留本商品结算名次、原始结算金额或档位、统计期和抖音作品链接。附上至少 3 条作品的口播原文即可分析。"
                  : gmvFile
                  ? "报告需有视频链接、标题、成交金额排名、精确成交金额及统计开始和截止日期。请保留官方排名，完整前十为 1 至 10 名。导入后可提取视频原文。"
                  : "每份报告提交一种排名，需有抖音作品链接和标题。导入后可从视频提取口播。结算榜同时提供官方结算名次、结算金额原始值、近30天统计起止日，可附销量。成交 GMV 榜提供精确逐视频成交额。"}
                最多 2,000 行，文件不超过 6 MiB。
              </p>
            </>
          ) : (
            <>
              <Field label="读取 JSON 文件（也可直接粘贴）">
                <input
                  type="file"
                  accept=".json,application/json"
                  onChange={async (e) => {
                    const file = e.currentTarget.files?.[0];
                    if (!file) return;
                    if (file.size > 6_000_000) {
                      setErr("请选择小于 6 MB 的数据文件。");
                      return;
                    }
                    try {
                      setInput(await file.text());
                      setErr("");
                    } catch {
                      setErr("无法读取该文件，请重新选择。");
                    }
                  }}
                />
              </Field>
              <Field label="视频记录">
                <textarea
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  required
                  rows={5}
                  placeholder='[{"url":"…","title":"…","platform":"…"}]'
                />
              </Field>
              <p className="hint">
                每条记录填写 url、title、platform。
                {stage === "discovery"
                  ? "另填 publishedAt、commerce（true）、likes 和 format。形式填真人口播、横屏电子音、竖屏电子音或竖屏极短视频。"
                  : stage === "buyin"
                    ? board === "settlement"
                      ? "填写 settlementRank、settlementAmountText、transcript，以及 periodStart、periodEnd 或 periodLabel（近30天）、observedOn。"
                      : "两榜均需抖音作品链接。结算榜填 settlementRank、settlementAmountText、periodStart、periodEnd，销量原值填 salesVolumeText。精确成交榜填 gmv（元）。如已核对口播，可附 transcript。"
                    : "填写实际发布平台、口播原文 transcript 和内容相似依据 matchReason。可附粉丝数 followerCount、带货 commerce、同品类 sameCategory、同卖点 sameSellingPoint、直播切片 liveClip 和信息流 feedAd。未知项留空，交由人工核验。"}
                {board === "settlement" ? "" : "productCards 记录该视频实际关联的商品链接。发布者附的购买链接使用 source=publisher_link。"}
              </p>
            </>
          )}
          <Problem text={err} />
          <button disabled={busy || !available} className="primary">
            提交数据
          </button>
        </form>
      )}
    </div>
  );
}
