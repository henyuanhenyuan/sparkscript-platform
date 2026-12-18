export type Session = {
  authenticated: boolean;
  name: string;
  isAdmin: boolean;
  selfHosted?: boolean;
  user?: { id: string; email: string; name: string };
  roles: string[];
  permissions: string[];
};

export type SessionInfo = {
  id: string;
  createdAt: string;
  expiresAt: string;
  userAgent: string;
  ip: string;
  current: boolean;
};

export type ScriptStatus = "needs_work" | "in_review" | "revision_ready" | "approved" | "rejected";
export type TemplateSlice = {
  index: number;
  text: string;
  startMs: number;
  endMs: number;
  hasFrame: boolean;
};
export type TemplateMapping = {
  taskId: string;
  benchmarkId: string;
  standardId: string;
  templateTitle: string;
  line: number;
  paragraph: number;
  section: "opening" | "point-1" | "point-2" | "point-3" | "closing";
  speechSource: TemplateSlice | null;
  visualSource: TemplateSlice | null;
  confirmedQuote: string;
};
export type Segment = {
  id: string; label: string; mode: string; speech: string; visual: string;
  standardScriptId?: string; standardTitle?: string; standardDocument?: string;
  sourceLine?: number; sourceParagraph?: number; sourceSection?: string; sourceKind?: string;
  sectionId?: "opening" | "point-1" | "point-2" | "point-3" | "closing";
  referenceImages?: string[]; referenceScriptId?: string; referenceTitle?: string; referenceDocument?: string;
  sourceVideoId?: string; sourceVideoTitle?: string; sourceVideoUrl?: string;
  sourceFrameIndex?: number; sourceFrameText?: string; sourceFrameUrl?: string;
  pointLabels?: string[]; benchmarkBoundary?: "opening" | "closing";
  templateMapping?: TemplateMapping;
};
export type ProductCard = { url?: string; productId?: string; title?: string; matched?: boolean; source?:string };
export type Reference = {
  name: string; url: string; scope: string; platform?:string;
  productCards?: ProductCard[]; cardChecked?: boolean;
  officialRowId?: string; sourceUrl?: string; workUrl?: string | null;
  linkStatus?: "verified" | "pending";
};
export type SentenceLock = { segmentId: string; speech: string; visual: string; name: string; at: string; benchmarkQuote?:boolean };

export type ScriptRecord = {
  id: string;
  title: string;
  creator: string;
  product: string;
  status: ScriptStatus;
  version: number;
  segments: Segment[];
  sentenceMode?: boolean;
  sentenceLocks?: SentenceLock[];
  lockedSegmentIds?: string[];
  references: Reference[];
  tags: string[];
  facts: string[];
  updatedAt: string;
  createdAt: string;
  feedbackCount?: number;
  wordCount?: number;
  rejection?: { version: number; name: string; rejectedAt: string; previousStatus: ScriptStatus };
  aiCheck?: { version: number; summary: string; checkedAt: string };
  confirmation?: { version: number; name: string; confirmedAt: string };
};

export type Feedback = {
  id: string;
  scriptId: string;
  scriptTitle?: string;
  segmentId: string;
  segmentLabel?: string;
  baseVersion: number;
  originalText: string;
  proposedText: string;
  proposedVisual: string;
  reason: string;
  tags: string[];
  referenceUrl: string;
  authorName: string;
  status: "draft" | "submitted" | "resolved";
  revision: number;
  createdAt: string;
  updatedAt: string;
  resolution?: string;
  canEdit?: boolean;
  canReview?: boolean;
};

export type Version = {
  id: string;
  number: number;
  segments: Segment[];
  summary: string;
  authorName: string;
  createdAt: string;
};

export type Review = {
  id: string;
  scriptId: string;
  scriptTitle?: string;
  authorName: string;
  status: "pending" | "completed";
  feedbackIds: string[];
  createdAt: string;
  completedAt?: string;
  summary?: string;
};

export type Rule = { id: string; title: string; detail: string; example?: string };

export type TaskStage =
  | "facts"
  | "selling_points"
  | "douyin_search"
  | "benchmarks"
  | "creator"
  | "scripts"
  | "completed";

export type TaskBenchmark = {
  id: string;
  title: string;
  url: string;
  source: "buyin" | "douyin" | "provided";
  reason: string;
  role?: "hook" | "selling";
  hookLibraryId?: string;
  hookRevision?: number;
  structure?: Array<{ label?: string; keep: boolean; reason?: string }>;
};

export type BenchmarkDecision = {
  benchmarkId: string;
  verdict: "accepted" | "partial" | "rejected";
  reason: string;
  use: boolean;
};

export type BenchmarkJudgment = BenchmarkDecision & {
  id: string;
  actor: string;
  at: string;
  taskRevision: number;
  candidate: TaskBenchmark;
  productName: string;
  creators: string[];
};

export type CreatorAnalysis = { creator: string; summary: string; videoUrls: string[] };

export type ProductPipeline = {
  version?: number;
  sellingRevision?: number;
  buyin?: { top10?: unknown[]; points?: unknown[]; observedOn?: string; category?: string };
  searchBasis?: { top10?: unknown[]; points?: unknown[]; observedOn?: string; category?: string };
  media?: unknown;
  douyin?: { results?: unknown[]; observedOn?: string };
  progress?: { step: string; state: string; message: string; at?: string; actor?: string };
};

export type ProductTask = {
  id: string;
  productName: string;
  productUrl: string;
  specification: string;
  creators: string[];
  scriptCount: number;
  candidateTarget?: number;
  brief: string;
  stage: TaskStage;
  revision: number;
  pipeline?: ProductPipeline;
  facts: { summary: string; evidenceUrls: string[]; complete: boolean };
  benchmarks: TaskBenchmark[];
  benchmarksApproved: boolean;
  approvedBenchmarkIds: string[];
  approvedBy?: string;
  approvedAt?: string;
  benchmarkJudgments?: BenchmarkJudgment[];
  creatorAnalysis: CreatorAnalysis[];
  creatorAnalysisComplete: boolean;
  scriptIds: string[];
  events: Array<{ action: string; actor: string; at: string }>;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
};

export type PipelinePlan = {
  taskId: string;
  expectedRevision: number;
  step: string;
  blocker: string;
  owner: string;
  nextAction: string;
  queries: Array<{ query: string; url: string }>;
};

export type PipelineStepKey = "selling_points" | "search" | "screening" | "creator" | "script";
export type PipelineStepStatus = "queued" | "running" | "awaiting_review" | "passed" | "rejected" | "failed";

export type PipelineStep = {
  step: PipelineStepKey;
  status: PipelineStepStatus;
  aiOutput?: Record<string, unknown> | null;
  reason?: string;
  actor?: string;
  startedAt?: string;
  updatedAt?: string;
};

export type TaskPipelineState = {
  taskId: string;
  currentStep: PipelineStepKey | null;
  steps: PipelineStep[];
};

export type CreatorCandidate = {
  name: string;
  summary: string;
  style?: string;
  category?: string;
  platform?: string;
  persona?: string;
  reason?: string;
};

export type CollectionStatus = Record<string, { status: string; message?: string }>;

export type RpaStatus = {
  taskId?: string;
  stage: "selling_points" | "douyin_search";
  status: "requested" | "running" | "blocked" | "done";
  message: string;
  requestedBy?: string;
  requestedAt?: string;
  claimedBy?: string;
  claimedAt?: string;
  agentOnline: boolean;
  yingdaoOnline: boolean;
  graceSeconds?: number;
};

export type ScriptDraft = {
  taskId: string;
  product: string;
  creator: string;
  title: string;
  tags: string[];
  facts: string[];
  segments: Array<{ id: string; label: string; mode: string; speech: string; visual: string }>;
  references: Array<{ name: string; url: string; scope: string }>;
};

export type ScriptDraftJob = {
  taskId: string;
  status: "running" | "done" | "failed";
  message: string;
  total: number;
  done: number;
  drafts: ScriptDraft[];
  requestedBy?: string;
  startedAt?: string;
  finishedAt?: string;
};

export type HookStatus = "pending" | "ready" | "archived";

export type HookMetrics = {
  likes: number | null;
  comments: number | null;
  shares: number | null;
  salesAmount: number | null;
  observedOn: string;
  evidenceUrl: string;
};

export type HookInput = {
  title: string;
  sourceUrl: string;
  sourceProduct: string;
  creator: string;
  category: string;
  publishedOn: string;
  openingTimeRange: string;
  openingText: string;
  visualNotes: string;
  audioNotes: string;
  whyItWorks: string;
  needs: string[];
  emotions: string[];
  forms: string[];
  suitableFor: string;
  unsuitableFor: string;
  evidenceNote: string;
  videoReviewed: boolean;
  audioReviewed: boolean;
  metrics: HookMetrics;
  status: HookStatus;
};

export type HookRecord = HookInput & {
  id: string;
  revision: number;
  createdBy: string;
  updatedBy: string;
  createdAt: string;
  updatedAt: string;
};

export type AdminUser = {
  id: string;
  email: string;
  name: string;
  isActive: boolean;
  createdAt: string;
  lastLoginAt: string | null;
  roles: string[];
};

export type RoleRecord = {
  name: string;
  description: string;
  builtin: boolean;
  createdAt: string;
  permissions: string[];
  userCount: number;
};

export type ModelInfo = { name: string; size: number; modifiedAt: string };

export type ModelProvider = "ollama" | "openai-compatible";

export type ModelSettings = {
  current: string;
  source: "db" | "env";
  embedModel: string;
  autonomy: "suggest" | "draft" | "auto";
  provider?: ModelProvider;
  baseUrl?: string;
  chatModel?: string;
  apiKeySet?: boolean;
  updatedAt?: string;
  updatedBy?: string;
  available: { online: boolean; models: ModelInfo[] };
};

export type QueueRow = {
  kind: "task" | "script";
  id: string;
  title: string;
  detail: string;
  action: string;
  panel?: string;
};

export type HomeQueues = { select: QueueRow[]; review: QueueRow[]; waiting: QueueRow[] };

export type WorkbenchData = {
  scripts: ScriptRecord[];
  feedback: Feedback[];
  reviews: Review[];
  rules: Rule[];
  queues: HomeQueues;
  pipeline?: QueueRow[];
  user: { authenticated: boolean; name: string; isAdmin: boolean; selfHosted?: boolean };
  project: { name: string; subtitle: string };
  automaticRewrite?: {
    enabled: boolean;
    online: boolean;
    jobs: Array<{
      scriptId: string;
      status: string;
      lastError: string | null;
      canRetry?: boolean;
      retryHint?: string;
      failureReason?: string;
    }>;
  };
};

export type ExportBundle = {
  exportedAt: string;
  script: ScriptRecord;
  versions: Version[];
  feedback: Feedback[];
  reviews: Review[];
  statusHistory: NonNullable<ScriptDetail["statusHistory"]>;
};

export type ScriptDetail = {
  script: ScriptRecord;
  versions: Version[];
  feedback: Feedback[];
  reviews: Review[];
  statusHistory?: Array<{
    id: string;
    version: number;
    action: "reject" | "restore";
    previousStatus: ScriptStatus;
    nextStatus: ScriptStatus;
    authorName: string;
    createdAt: string;
  }>;
  user: { authenticated: boolean; name: string; isAdmin: boolean; selfHosted?: boolean };
};

export type MetricsSnapshot = {
  generatedAt: string;
  scripts: { total: number; byStatus: Record<string, number> };
  feedback: { total: number; byStatus: Record<string, number> };
  reviews: { total: number; byStatus: Record<string, number> };
  queue: { enabled: boolean; online: boolean; total: number; byStatus: Record<string, number> };
  tasks: { total: number; byStage: Record<string, number> };
  hooks: { total: number; byStatus: Record<string, number> };
  rules: { total: number };
  trend: Array<{ date: string; submitted: number; resolved: number; approved: number }>;
};

export type KnowledgeKind =
  | "rule"
  | "hook"
  | "script"
  | "feedback"
  | "standard"
  | "case"
  | "method"
  | "memory"
  | "collection"
  | "creator"
  | "task"
  | "decision";

export type KnowledgeResult = {
  id: string;
  kind: KnowledgeKind;
  sourceId: string;
  title: string;
  content: string;
  metadata: Record<string, unknown>;
  score?: number;
  hybridScore?: number;
};

export type KnowledgeResponse = {
  query: string;
  kind: KnowledgeKind | null;
  results: KnowledgeResult[];
  counts: Record<KnowledgeKind, number>;
  indexed: number;
};

export type KnowledgeRebuild = {
  documents: number;
  embedded: number;
  skipped: number;
  removed: number;
  byKind: Record<KnowledgeKind, number>;
};

export type MemoryScope = "global" | "product" | "creator";

export type MemoryRecord = {
  id: string;
  scope: MemoryScope;
  scopeValue: string;
  title: string;
  content: string;
  status: "active" | "archived";
  revision: number;
  authorName: string;
  createdAt: string;
  updatedAt: string;
};

export type MemoryList = {
  memories: MemoryRecord[];
  counts: Record<MemoryScope, number>;
};

export type McpServer = {
  id: string;
  name: string;
  url: string;
  note: string;
  enabled: boolean;
  tokenSet: boolean;
  status?: "unknown" | "online" | "offline";
};

export type McpServerList = {
  servers: McpServer[];
  reserved: boolean;
};

export type DouyinLoginState = {
  configured: boolean;
  cookieCount: number;
  updatedAt?: string;
  updatedBy?: string;
  note?: string;
  cookieFile?: string;
};

export type Skill = {
  id: string;
  name: string;
  description: string;
  prompt: string;
  enabled: boolean;
  revision: number;
};

export type SkillList = {
  skills: Skill[];
  reserved: boolean;
};

export type CreatorRecord = {
  id: string;
  name: string;
  styleTags?: CreatorStyleTag[];
  styleSuggestions?: (CreatorStyleTag & {evidence:string})[];
  status: "active" | "archived";
  revision: number;
  summary: string;
  style: string;
  videoUrls: string[];
  tags: string[];
  category: string;
  platform: string;
  profileUrl: string;
  followers: number | null;
  notes: string;
  source?: "library" | "ai";
  createdAt: string;
  updatedAt: string;
};

export type CreatorStyleTag = {label:string;source:"ai"|"manual"};

export type CreatorList = {
  creators: CreatorRecord[];
  counts: Record<"active" | "archived", number>;
};

export type CollectionKind = "video" | "phrase";

export type CollectionRecord = {
  id: string;
  kind: CollectionKind;
  status: "active" | "archived";
  revision: number;
  sourceUrl: string;
  publishedOn: string;
  title: string;
  category: string;
  sellingPoints: string[];
  transcript: string;
  notes: string;
  structure: Array<Record<string, unknown>>;
  shoppingCart: boolean;
  creator: string;
  followers: number | null;
  openingBorrowable: boolean;
  productBorrowable: boolean;
  goldenQuote: string;
  applicableCategories: string[];
  archivedAt: string;
  createdAt: string;
  updatedAt: string;
};

export type CollectionList = {
  collections: CollectionRecord[];
  counts: Record<CollectionKind, number>;
};

export type AssistantMessage = {
  id: string;
  conversationId: string;
  role: "user" | "assistant";
  content: string;
  context: Record<string, unknown>;
  createdAt: string;
};

export type AssistantSource = {
  kind: string;
  title: string;
  content: string;
  score?: number;
};

export type AssistantAction = {
  id: string;
  tool: string;
  label: string;
  risk: "write" | "destructive";
  payload: Record<string, unknown>;
  expiresAt?: string;
};

export type AssistantAnswer = {
  conversationId: string;
  answer: string;
  sources: AssistantSource[];
  context: Record<string, unknown>;
  pendingAction?: AssistantAction | null;
};

export type ReviewDecision = {
  id: string;
  targetType: "task" | "script" | "hook" | "memory" | "creator" | "step";
  targetId: string;
  stage: string;
  verdict: "pass" | "reject";
  reason: string;
  actor: string;
  metadata: Record<string, unknown>;
  createdAt: string;
};
