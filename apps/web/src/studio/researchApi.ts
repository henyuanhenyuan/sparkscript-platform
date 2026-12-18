import { api } from "../core/api";
import type { CreatorStyleTag, ProductCard } from "../core/types";
import { stageLabels } from "./stageLabels";
export { stageLabels } from "./stageLabels";

export const formats = ["真人口播", "横屏电子音", "竖屏电子音", "竖屏极短视频"];
export type SourceStage = "discovery" | "buyin" | "benchmarks";
export type Step = SourceStage | "analysis" | "script" | "complete";
export type Stage = Exclude<Step, "complete">;
export type RegenerationSource = { scriptId: string; version: number; title: string; reason: string };
export type StyleFeature = {
  name: string;
  tags?: string[];
  examples: { videoId: string; title: string; url: string; quote: string }[];
};
export type StyleMatch = {
  benchmarkIds: string[];
  features: StyleFeature[];
  recommendations: {
    creatorId: string;
    name: string;
    tags: CreatorStyleTag[];
    features: StyleFeature[];
  }[];
};
export type ResearchRun = {
  id: string;
  taskId: string;
  action: SourceStage | "analyze" | "generate" | "rewrite_candidate" | "carts" | "benchmark_carts" | "benchmark_linked" | "continue" |
    "buyin_speech" | "benchmark_speech";
  status: "queued" | "running" | "completed" | "error";
  error?: string;
};
export type ResearchFlow = {
  status: "idle" | "running" | "waiting" | "completed" | "error";
  stage: Stage;
  reason?: string;
  waitReason?: string;
};
export type StageAccess = {
  ready: boolean;
  reason: string;
  nextRequired: Stage | null;
};
export type MatchEvidence = {
  matchType?: "same_product" | "similar_product" | "similar_content";
  matchReason?: string;
  similarityEvidence?: string;
  searchQuery?: string;
};
export type Video = MatchEvidence & {
  speech?: {
    status: "ready" | "no_speech" | "error";
    message?: string;
    slices: SpeechSlice[];
  };
  standardScriptId?: string;
  id: string;
  url: string;
  title: string;
  platform: string;
  productUrl?: string;
  publishedAt?: string;
  likes?: number;
  format?: string;
  commerce?: boolean;
  followerCount?: number;
  sameCategory?: boolean;
  sameSellingPoint?: boolean;
  selfReference?: boolean;
  source?: string;
  matchedSellingPoints?: string[];
  liveClip?: boolean;
  feedAd?: boolean;
  eligibilityMissing?: string[];
  benchmarkCheck?: { by: string; at: string; note: string };
  gmv?: number;
  gmvCents?: number | string;
  gmvRank?: number;
  settlementRank?: number;
  settlementAmountText?: string;
  settlementAmount?: string;
  settlementUnit?: string;
  salesVolumeText?: string;
  salesVolume?: number;
  gmvMetric?: string;
  gmvSourceUrl?: string;
  sourceUnit?: string;
  periodStart?: string;
  periodEnd?: string;
  periodLabel?: string;
  observedOn?: string;
  description?: string;
  transcript?: string;
  transcriptBy?: string;
  douyinText?: string;
  sourceUrl?: string;
  query?: string;
  searchUrl?: string;
  productEvidenceUrl?: string;
  interactionEvidenceUrl?: string;
  openingText?: string;
  closingText?: string;
  suggestedOpening?: string;
  suggestedClosing?: string;
  productCards?: ProductCard[];
  cardChecked?: boolean;
  cartCheckedAt?: string;
  cartSelectionStatus?: "missing" | "same" | "related" | "different" | "check" | "self";
  anchorLookupComplete?: boolean;
};
export type BatchScript = {
  scriptId: string;
  benchmarkId: string;
  benchmarkTitle: string;
  title: string;
};
export type AICreatorProfile = {
  name: string;
  style: string;
  tags: string[];
  selectedTags?: string[];
  sourceVideoIds?: string[];
  generatedAt?: string;
  editedAt?: string;
  fallback?: boolean;
};
export type ScriptCandidateSegment = {
  id: string;
  label: string;
  mode: string;
  speech: string;
  visual: string;
  referenceImages?: string[];
  referenceScriptId?: string;
  referenceTitle?: string;
  referenceDocument?: string;
  sourceVideoId?: string;
  sourceVideoTitle?: string;
  sourceVideoUrl?: string;
  sourceFrameIndex?: number;
  sourceFrameText?: string;
  sourceFrameUrl?: string;
};
export type ScriptCandidate = {
  id: string;
  index: number;
  title: string;
  segments: ScriptCandidateSegment[];
  createdAt: string;
  status: "ready" | "error";
  error?: string | null;
  inputHash?: string;
  stale?: boolean;
  references?: unknown[];
  knowledgeReferences?: unknown[];
  writingReferences?: unknown[];
  plan?: unknown[];
};
export type ScriptCandidateBatch = {
  id: string;
  createdAt: string;
  inputHash?: string;
  stale?: boolean;
  benchmarkIds: string[];
  candidateCount: number;
  candidates: ScriptCandidate[];
  quality?: {
    candidates: number;
    ready: number;
    segments: number;
    segmentsWithFrames: number;
    frameCoverage: number;
    minSegmentChars: number;
    maxSegmentChars: number;
  };
};
export type RankedVideo = Omit<Video, "url"> & {
  url: string | null;
  author?: string;
  linkStatus?: "verified" | "pending";
  evidenceType?: "official_report_row";
  officialRowId?: string;
  sourceSnapshotId?: string;
};
export type Point = {
  label: string;
  writingBrief?: {
    status: "supported" | "needs_verification";
    evidenceIndexes: number[];
    audience?: string;
    scene?: string;
    problem?: string;
    detail?: string;
    benefit?: string;
    speech?: string;
    visual?: string;
    missing?: string;
  };
  videoCount?: number;
  coverageRatio?: number;
  coverageTotal?: number;
  firstMentionCount?: number;
  firstMentionConsensus?: boolean;
  averageMentionOrder?: number | null;
  independentTotal?: number;
  independentVideoCount?: number;
  independentFirstMentionCount?: number;
  independentAverageMentionOrder?: number;
  score: number;
  primaryMentions: number;
  secondaryMentions: number;
  primaryEvidenceCount?: number;
  secondaryEvidenceCount?: number;
  evidence: {
    videoId: string;
    videoUrl?: string;
    quote: string;
    emphasis?: string;
    field?: string;
    quoteStart?: number;
    mentionStart?: number;
    sliceIndex?: number;
    startMs?: number;
    endMs?: number;
  }[];
};
export type SpeechSlice = {
  index: number;
  text: string;
  startMs: number;
  endMs: number;
  hasFrame: boolean;
  frameMs?: number;
};
export type TaskRow = {
  id: string;
  revision: number;
  productName: string;
  productUrl: string;
  category: string;
  candidateCount: number;
  sampleSize: number;
  step: Step;
  updatedAt: string;
  createdAt: string;
  scriptId?: string | null;
};
export type BenchmarkPublicationWindow = { start: string; end: string };

export type Research = TaskRow & {
  buyinPromotionId?: string | null;
  manualSku?: string | null;
  resolvedProductUrl?: string;
  productResolution?: "verified" | "ambiguous" | "unconfirmed";
  analysisVideos?: RankedVideo[];
  gmvCoverage?: Pick<Video, "periodStart" | "periodEnd" | "periodLabel" | "observedOn"> & {
    scope: "official" | "complete_details" | "partial"; observedVideos: number; shownVideos: number; totalVideos?: number;
  };
  douyinRead?: { status: string; requested: number; received: number; message?: string };
  continuedRun?: ResearchRun;
  flow?: ResearchFlow;
  scriptFormat?: "standard";
  stageAccess?: Partial<Record<Stage, StageAccess>>;
  rejectedBenchmarks?: {
    snapshot?: Partial<Video>;
    replacedBy?: {
      id: string;
      title: string;
      url: string;
      at: string;
      sourceUrl?: string;
    };
    videoId: string;
    title: string;
    url: string;
    reason: string;
    by: string;
    at: string;
  }[];
  rejectedBenchmarkRounds?: {
    revision: number;
    by: string;
    at: string;
    reason: string;
    searchQueries: string[];
    nextSearchQueries: string[];
    benchmarkPublicationWindow?: BenchmarkPublicationWindow | null;
    candidates: Pick<Video, "id" | "title" | "url" | "publishedAt">[];
    acceptedIds: string[];
  }[];
  creatorId?: string | null;
  creatorName?: string | null;
  creatorStyleTags?: CreatorStyleTag[];
  creatorMode?: "library" | "ai" | null;
  aiCreator?: AICreatorProfile | null;
  scriptResults?: BatchScript[];
  scriptCandidateCount?: number;
  scriptCandidateBatch?: ScriptCandidateBatch;
  scriptAdoptedAt?: string | null;
  windowStart: string;
  windowEnd: string;
  batchPresented: boolean;
  lastImport?: {
    stage: SourceStage;
    sourceUrl: string;
    received: number;
    distinctEligible: number;
    excluded: number;
    method: string;
    observedAt: string;
  } | null;
  sourceReports?: Partial<
    Record<
      SourceStage,
      {
        leadCount?: number;
        searchCount?: number;
        searchedProviders?: string[];
        benchmarkPublicationWindow?: BenchmarkPublicationWindow;
        warnings?: string[];
        leads?: (MatchEvidence & {
          url: string;
          title: string;
          platform: string;
          productRelation?: string;
          publishedAt?: string | null;
          likes?: number | null;
          format?: string | null;
          productCards?: ProductCard[];
          cardChecked?: boolean;
        })[];
        sourceUrl?: string;
        successfulSourceUrl?: string;
        importedAt?: string;
        searchSucceeded?: boolean;
        collectedAt?: string;
        cartLookup?: {
          collectedAt: string;
          requested: number;
          attempted: number;
          checked: number;
          withCards: number;
          remaining: number;
          warnings: string[];
        };
        linkedReplacement?: {
          collectedAt: string;
          requested: number;
          replaced: number;
          remaining: number;
          pairs: {oldId:string; oldUrl:string; newId:string; newUrl:string}[];
          warnings: string[];
        };
        snapshot?: {
          id: string;
          periodStart?: string;
          periodEnd?: string;
          periodLabel?: string;
          observedOn?: string;
          observedAt: string;
        };
        searches?: {
          query: string;
          platform?: string;
          provider?: string;
          searchUrl?: string;
          observedOn: string;
          candidates: number | null;
          status?: "completed" | "partial" | "failed";
          candidateIds?: string[];
          collectedAt: string;
        }[];
      }
    >
  >;
  discovery: {
    total: number;
    counts: Record<string, number>;
    highLikes: number;
    highRatio: number;
    formatStats?: Record<
      string,
      { total: number; high: number; ratio: number | null }
    >;
    leadFormatStats?: Record<
      string,
      { total: number; high: number; ratio: number | null }
    >;
    leadFormatCounts?: Record<string, number>;
    leadFormatTotal?: number;
    recommendedFormats?: string[];
    sample: Video[];
    sampleHighLikes?: number;
    highTarget?: number;
    ordinaryTarget?: number;
    missingHigh?: number;
    missingOrdinary?: number;
    balancedReady?: boolean;
    ready: boolean;
    highMissing?: number;
    lowMissing?: number;
  };
  buyin: RankedVideo[];
  settlement?: RankedVideo[];
  settlementAnalysis?: Pick<Video, "periodStart" | "periodEnd" | "periodLabel" | "observedOn">;
  settlementPreview?: Pick<Video, "periodStart" | "periodEnd" | "periodLabel" | "observedOn"> & {
    status: "waiting" | "available" | "ready";
    boardCount: number;
    samples: Pick<RankedVideo, "id" | "url" | "title" | "author" | "settlementRank">[];
    points: Point[];
    sourceUrl?: string;
    error?: string;
  };
  analysisBasis?: "gmv" | "settlement";
  analysisIndependentTotal?: number;
  points: Point[];
  query: string;
  searchQueries?: string[];
  searchTerms?: string[];
  benchmarks: Video[];
  benchmarkCartPending?: number;
  benchmarkLinkedPending?: number;
  acceptedIds: string[];
  generationBenchmarkIds?: string[];
  reviewed: boolean;
};
export type ResearchSourceReport = NonNullable<NonNullable<Research["sourceReports"]>[SourceStage]>;
export const researchPath = (id: string) =>
  "/api/research/" + encodeURIComponent(id);
const standardPath = (id: string) =>
  "/api/research/standard-scripts/" + encodeURIComponent(id);
export const standardFrameUrl = (id: string, file: string) =>
  standardPath(id) + "/frames/" + encodeURIComponent(file);
export const research = {
  list: (signal?: AbortSignal) =>
    api.get<{ tasks: TaskRow[] }>("/api/research", signal),
  get: (id: string, signal?: AbortSignal) =>
    api.get<Research>(researchPath(id) + "?view=compact", signal),
  selectForGeneration: (task: Research, benchmarkIds: string[]) =>
    api.put<Research>(researchPath(task.id) + "/generation-selection", { revision: task.revision, benchmarkIds }),
  matchStyle: (task: Research) =>
    api.post<StyleMatch>(researchPath(task.id) + "/style-match", { revision: task.revision }),
  selectCreator: (task: Research, creatorId: string | null, styleTags?: string[]) =>
    api.put<Research>(researchPath(task.id) + "/creator", { revision: task.revision, creatorId, styleTags }),
  selectCreatorMode: (task: Research, mode: "library" | "ai") =>
    api.put<Research>(researchPath(task.id) + "/creator-mode", { revision: task.revision, mode }),
  generateAiCreator: (task: Research) =>
    api.post<Research>(researchPath(task.id) + "/ai-creator", { revision: task.revision }),
  saveAiCreator: (task: Research, profile: { name: string; style: string; tags: string[] }) =>
    api.put<Research>(researchPath(task.id) + "/ai-creator", { revision: task.revision, ...profile }),
  selectAiCreatorTags: (task: Research, tags: string[]) =>
    api.put<Research>(researchPath(task.id) + "/ai-creator-selection", { revision: task.revision, tags }),
  adoptCandidate: (task: Pick<TaskRow, "id" | "revision">, candidateId: string) =>
    api.post<{ task: Research; script: { scriptId: string; title: string } }>(
      researchPath(task.id) + "/script-candidates/" + encodeURIComponent(candidateId) + "/adopt",
      { revision: task.revision },
    ),
  sourceReport: (id: string, stage: SourceStage, signal?: AbortSignal) =>
    api.get<ResearchSourceReport>(researchPath(id) + "/source-report/" + stage, signal),
  create: (payload: unknown) => api.post<Research>("/api/research", payload),
  removeRecord: (task: Pick<TaskRow, "id" | "revision">) =>
    api.del<{ deleted: string }>(researchPath(task.id) + "?revision=" + task.revision),
  importBuyinFile: (task: Research, form: FormData) =>
    api.postForm<Research>(researchPath(task.id) + "/import/buyin/file", form),
  confirmDiscoveryFormat: (task: Research, videoUrl: string, format: string) =>
    api.patch<Research>(researchPath(task.id) + "/discovery/format", {
      revision: task.revision,
      videoUrl,
      format,
    }),
  act: (task: Research, route: string, payload: Record<string, unknown> = {}) =>
    api.post<Research>(researchPath(task.id) + "/" + route, {
      ...payload,
      revision: task.revision,
    }),
  remove: (task: Research, videoId: string, reason = "") =>
    api.del<Research>(
      researchPath(task.id) +
        "/benchmarks/" +
        encodeURIComponent(videoId) +
        "?revision=" +
        encodeURIComponent(task.revision) +
        (reason.trim() ? "&reason=" + encodeURIComponent(reason.trim()) : ""),
    ),
};

export const nameOf = (t: { productName?: string; productUrl: string }) =>
  t.productName || t.productUrl;
