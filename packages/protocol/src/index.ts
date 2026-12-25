// Faraday Protocol (FP/1): shared vocabulary for every client and the daemon.
// One schema source for commands, events, policy actions, tools and passports.

export const PROTOCOL_VERSION = 1 as const;

export type Depth = "guided" | "standard" | "expert";
export type AccessMode = "ask" | "auto" | "full";
export type RunMode = "build" | "plan" | "review" | "ask" | "research";
export type RouteName = "auto" | "deep" | "fast" | "private";
export type ThemeName = "nebula-dark" | "nebula-light" | "obsidian" | "slate";

export const DEPTHS: readonly Depth[] = ["guided", "standard", "expert"];
export const ACCESS_MODES: readonly AccessMode[] = ["ask", "auto", "full"];
export const RUN_MODES: readonly RunMode[] = ["build", "plan", "review", "ask", "research"];
export const ROUTES: readonly RouteName[] = ["auto", "deep", "fast", "private"];
export const THEMES: readonly ThemeName[] = ["nebula-dark", "nebula-light", "obsidian", "slate"];

export const DEFAULT_ACCESS_BY_DEPTH: Record<Depth, AccessMode> = {
  guided: "ask",
  standard: "ask",
  expert: "auto",
};

export const FULL_ACCESS_PHRASE = "I allow full access";

export function defaultAccessForDepth(depth: Depth): AccessMode {
  return DEFAULT_ACCESS_BY_DEPTH[depth] ?? "ask";
}

// ---------------------------------------------------------------------------
// Actions and policy

export type ActionKind =
  | "read"
  | "write"
  | "execute"
  | "network"
  | "external_send"
  | "spend"
  | "publish"
  | "credentials"
  | "desktop"
  | "destructive"
  | "config";

export const OWNER_ACT_KINDS: readonly ActionKind[] = [
  "external_send",
  "spend",
  "publish",
  "credentials",
  "destructive",
];

export interface ActionPreview {
  kind: "diff" | "command" | "text" | "file" | "screen" | "none";
  body: string;
}

export interface ActionEffects {
  files?: string[];
  hosts?: string[];
  accounts?: string[];
  devices?: string[];
  moneyUsd?: number;
  /** A yes covers this one time. No session or project permission is saved, and Full access does not skip the question. */
  onlyOnce?: boolean;
}

export type RiskLevel = "low" | "medium" | "high" | "owner_act";

export interface Action {
  kind: ActionKind;
  tool: string;
  summary: string;
  preview: ActionPreview;
  effects: ActionEffects;
  dataClasses: string[];
  reversible: boolean;
  risk: RiskLevel;
  ownerAct: boolean;
  args?: Record<string, unknown>;
}

export type VerdictKind = "allow" | "ask" | "deny";

export interface PolicyVerdict {
  verdict: VerdictKind;
  code: string;
  reason: string;
  alternative?: string;
  requiresSandbox?: boolean;
}

export type ApprovalDecision = "once" | "session" | "project" | "deny";

export interface Approval {
  id: string;
  sessionId?: string;
  runId?: string;
  action: Action;
  status: "pending" | "approved" | "denied" | "expired";
  decision?: ApprovalDecision;
  createdAt: number;
  expiresAt: number;
  decidedAt?: number;
}

export interface Grant {
  id: string;
  kind: ActionKind;
  tool: string;
  scope: "session" | "project";
  sessionId?: string;
  workspaceId?: string;
  createdAt: number;
  expiresAt?: number;
}

export interface FenceFinding {
  rule: string;
  kind: "path" | "secret" | "keyword";
  sample: string;
}

export interface FenceResult {
  blocked: boolean;
  findings: FenceFinding[];
  reason: string;
  receiptId?: string;
}

// ---------------------------------------------------------------------------
// Events

export type EventType =
  | "session.created"
  | "session.titled"
  | "turn.started"
  | "plan.updated"
  | "step.started"
  | "tool.requested"
  | "tool.started"
  | "tool.finished"
  | "approval.requested"
  | "approval.decided"
  | "assistant.delta"
  | "assistant.message"
  | "question.asked"
  | "question.answered"
  | "artifact.created"
  | "check.finished"
  | "turn.finished"
  | "turn.failed"
  | "turn.cancelled"
  | "receipt.issued"
  | "runner.created"
  | "runner.updated"
  | "runner.turn"
  | "runner.checkin"
  | "runner.finished"
  | "runner.failed"
  | "runner.stopped"
  | "lane.created"
  | "lane.updated"
  | "lane.finished"
  | "lane.merged"
  | "lane.rejected"
  | "app.granted"
  | "app.revoked"
  | "app.handoff"
  | "app.receipt"
  | "note";

export interface FaradayEvent {
  seq: number;
  sessionId: string;
  runId?: string;
  type: EventType;
  at: number;
  schemaVersion: typeof PROTOCOL_VERSION;
  data: Record<string, unknown>;
}

export interface PendingCommand {
  id: string;
  method: string;
  params: Record<string, unknown>;
  clientRequestId?: string;
}

export interface Reply {
  id: string;
  ok: boolean;
  result?: unknown;
  error?: { code: string; message: string; detail?: unknown };
}

export interface EventFrame {
  type: "event";
  event: FaradayEvent;
}

// ---------------------------------------------------------------------------
// Domain objects

export interface Workspace {
  id: string;
  name: string;
  path: string;
  isGit: boolean;
  private: boolean;
  createdAt: number;
}

export interface SessionRecord {
  id: string;
  workspaceId: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  lastMessage?: string;
}

export type RunStatus =
  | "queued"
  | "planning"
  | "acting"
  | "awaiting_approval"
  | "checking"
  | "reviewing"
  | "done"
  | "failed"
  | "cancelled";

export interface RunRecord {
  id: string;
  sessionId: string;
  workspaceId: string;
  status: RunStatus;
  mode: RunMode;
  access: AccessMode;
  route: RouteName;
  model: string;
  prompt: string;
  startedAt: number;
  finishedAt?: number;
  error?: string;
}

export interface Artifact {
  id: string;
  sessionId: string;
  runId?: string;
  kind: "diff" | "plan" | "report" | "check" | "document" | "site" | "image" | "picture";
  title: string;
  body: string;
  turn?: number;
  createdAt: number;
}

export interface CheckRecord {
  id: string;
  runId: string;
  sessionId: string;
  name: string;
  command: string;
  passed: boolean;
  output: string;
  durationMs: number;
  createdAt: number;
}

export interface Checkpoint {
  id: string;
  runId: string;
  sessionId: string;
  workspaceId: string;
  path: string;
  existed: boolean;
  before: string | null;
  after: string | null;
  createdAt: number;
  revertedAt?: number;
}

export interface AuditEntry {
  seq: number;
  at: number;
  kind: string;
  summary: string;
  sessionId?: string;
  runId?: string;
  data: Record<string, unknown>;
}

export interface Fact {
  id: string;
  scope: "personal" | "project" | "session" | "procedural" | "commitment";
  workspaceId?: string;
  text: string;
  source: string;
  confidence: number;
  privacy: "public" | "private";
  createdAt: number;
  expiresAt?: number;
}

export interface KnowledgeDoc {
  id: string;
  title: string;
  body: string;
  source: string;
  createdAt: number;
}

export interface SkillScope {
  modes?: RunMode[];
  agents?: string[];
  workspaces?: string[];
}

export interface SkillRecord {
  id: string;
  name: string;
  description: string;
  body: string;
  origin: "builtin" | "local" | "market";
  status: "draft" | "tested" | "active" | "retired";
  version: number;
  enabled: boolean;
  autoLoad: boolean;
  appliesTo?: SkillScope;
  lastUsedAt?: number;
  createdAt: number;
}

export type RunnerKind = "mission" | "loop";
export type RunnerStatus = "idle" | "running" | "paused" | "waiting" | "done" | "failed" | "stopped";

export interface RunnerRecord {
  id: string;
  kind: RunnerKind;
  title: string;
  objective: string;
  workspaceId: string;
  mode: RunMode;
  access: AccessMode;
  route: RouteName;
  skills: string[];
  helperId?: string;
  status: RunnerStatus;
  maxTurns: number;
  maxMinutes: number;
  checkinSeconds: number;
  maxIterations: number;
  exitCondition?: string;
  schedule?: JobSchedule;
  nextRunAt?: number;
  budgetTokens?: number;
  budgetUsd?: number;
  turns: number;
  iterations: number;
  sessionId?: string;
  lastRunId?: string;
  lastError?: string;
  stopReason?: string;
  progress: string[];
  createdAt: number;
  updatedAt: number;
  startedAt?: number;
  finishedAt?: number;
  nextCheckinAt?: number;
  lastCheckinAt?: number;
}

export type LaneStatus = "queued" | "running" | "done" | "failed" | "cancelled" | "merged" | "rejected";

export interface LaneRecord {
  id: string;
  helperId: string;
  helperName: string;
  title: string;
  prompt: string;
  mode: "review" | "build" | "plan" | "research";
  workspaceId: string;
  status: LaneStatus;
  output: string;
  changedFiles: string[];
  diff: string;
  skipped: string[];
  worktreePath?: string;
  changes?: Array<{ path: string; existed: boolean; before: string | null; after: string }>;
  durationMs: number;
  tokens?: number;
  costUsd?: number;
  error?: string;
  createdAt: number;
  finishedAt?: number;
  mergedAt?: number;
  rejectedAt?: number;
  receipt?: string;
}

export interface HelperScore {
  helperId: string;
  name: string;
  runs: number;
  successes: number;
  failures: number;
  avgDurationMs: number;
  tokens: number;
  costUsd: number;
  lastRunAt?: number;
  lastStatus?: string;
  circuitOpen: boolean;
  quotaState: "unknown" | "ok" | "limited" | "blocked";
  jobFit: string[];
  health: "available" | "unavailable" | "experimental";
}

export type WrappedAppTier =
  | "headless-cli"
  | "acp"
  | "mcp"
  | "browser-cdp"
  | "desktop-accessibility"
  | "pty-handoff"
  | "user-handoff";

export interface WrappedAppManifest {
  id: string;
  name: string;
  tier: WrappedAppTier;
  policyNote: string;
  authState: "not-needed" | "user-session" | "configured" | "unknown";
  allowedActions: string[];
  rateLimitPerMinute: number;
  approvalRule: "per-action" | "per-session" | "user-only";
  killSwitch: string;
  dataClasses: string[];
  proofCommand: string;
  automationAllowed: boolean;
  note: string;
}

export interface WrappedAppGrant {
  id: string;
  appId: string;
  actions: string[];
  createdAt: number;
  expiresAt: number;
  revokedAt?: number;
}

export interface WrappedAppReceipt {
  id: string;
  appId: string;
  action: string;
  at: number;
  summary: string;
  approved: boolean;
  result: string;
  canary?: boolean;
}

export interface HandoffRecord {
  id: string;
  appId: string;
  kind: "browser" | "pty";
  url?: string;
  command?: string;
  status: "open" | "closed";
  output: string;
  createdAt: number;
  closedAt?: number;
  note: string;
  /** Folder of a wrapped window, so it can be reopened there. */
  cwd?: string;
}

export interface WrappedAppInfo {
  manifest: WrappedAppManifest;
  grant?: WrappedAppGrant;
  status: "ready" | "needs-grant" | "user-only" | "blocked";
  receipts: WrappedAppReceipt[];
}

/** What Faraday may look at and change outside a project. Secrets are never read, whatever these say. */
export interface ReachSettings {
  /** computer: everything the owner's account can see. project: only the project and added folders, and it asks for the rest. */
  read: "project" | "computer";
  /** ask: each change outside the project needs a yes. project: no changes outside at all. */
  write: "project" | "ask";
  photos: boolean;
}

export interface HarnessSettings {
  defaultMode: RunMode;
  defaultRoute: RouteName;
  defaultAccess: AccessMode;
  maxSteps: number;
  turnTimeoutMs: number;
  checkinSeconds: number;
  missionMaxTurns: number;
  missionMaxMinutes: number;
  loopMaxIterations: number;
  loopMaxMinutes: number;
  compactionThreshold: number;
  helperConcurrency: number;
  skillAutoLoad: boolean;
  notifications: boolean;
  safetyCopy: boolean;
}

export type JobSchedule =
  | { kind: "once"; at: number }
  | { kind: "every"; minutes: number }
  | { kind: "hourly" }
  | { kind: "daily"; time: string }
  /** days: 0 is Sunday. */
  | { kind: "weekly"; days: number[]; time: string };

export interface JobRecord {
  id: string;
  /** A reminder only tells the owner. It starts no run. */
  kind?: "reminder";
  title: string;
  prompt: string;
  workspaceId?: string;
  schedule: JobSchedule;
  access: AccessMode;
  route: RouteName;
  mode: RunMode;
  enabled: boolean;
  createdAt: number;
  nextRunAt?: number;
  lastRunAt?: number;
  lastStatus?: string;
  lastSessionId?: string;
}

export interface OutboxDraft {
  id: string;
  to: string;
  subject: string;
  body: string;
  status: "draft" | "sent";
  createdAt: number;
  sentAt?: number;
}

export interface Passport {
  subjectType: "model" | "helper" | "sandbox" | "pack" | "connector" | "provider" | "fence";
  subjectId: string;
  version: string;
  environment: string;
  proofCommand: string;
  evidenceHash?: string;
  provedAt?: number;
  status: "proven" | "tested-with-fakes" | "experimental" | "unavailable" | "lapsed";
  reason?: string;
}

export interface HelperInfo {
  id: string;
  name: string;
  command: string;
  installed: boolean;
  version?: string;
  signedIn?: boolean;
  kind: "cli" | "web" | "local";
  family?: string;
  jobFit: string[];
  strengths?: string[];
  readOnly?: boolean;
  blockedReason?: string;
  reviewGuard?: "flags" | "copy";
  canDelegate?: boolean;
  reviewProof: Passport;
  status: "available" | "unavailable" | "experimental";
  note: string;
}

export type ConnectionState = "not_installed" | "installed" | "needs_login" | "connected";

export type LinkStep = "idle" | "installing" | "signing_in" | "checking";
export type LinkResult = "ready" | "unchecked" | "not_installed" | "broken" | "needs_sign_in" | "failed" | "timed_out" | "cancelled" | "unavailable";

/** Where the one-button link of Claude Code or Antigravity stands. Nothing in it holds a sign-in address or code. */
export interface LinkStatus {
  id: string;
  name: string;
  step: LinkStep;
  result: LinkResult;
  message: string;
  /** What the vendor's program said, cleaned. Shown only on request. */
  details?: string;
  installCommand: string;
  signInCommand: string;
  /** Where an install would write. */
  installsTo?: string;
  /** Set only when a program is at that place now, so an install replaces it. */
  replaces?: string;
  /** A broken program somewhere else, which an install does not touch. */
  leaves?: string;
  windowOpened?: boolean;
}

/** One catalog entry as the marketplace and wizard show it. */
export interface ConnectionView {
  id: string;
  name: string;
  kind: "agent-cli" | "wrapped-window" | "local-addon";
  summary: string;
  route?: "best-results" | "standard";
  bestFor?: string;
  userOperatedOnly: boolean;
  blockedReason?: string;
  installed: boolean;
  state: ConnectionState;
  nextStep: string;
  loginSteps: string[];
  /** True when the existing proof can be run from the app. */
  canCheck: boolean;
  /** True when an install command can be shown. Faraday never runs it. */
  canInstall: boolean;
  provedAt?: number;
  /** The last connection check, kept across restarts. Absent when never checked. */
  lastCheck?: { ok: boolean; at: number; note: string };
}

/** Install plan. Faraday shows the command; the owner runs it in the terminal. */
export interface ConnectionInstallPlan {
  id: string;
  command: string;
  note: string;
  loginSteps: string[];
}

export interface ConnectionCheckResult {
  ok: boolean;
  message: string;
  connection: ConnectionView;
}

export interface MetricEntry {
  id: string;
  at: number;
  kind: "model_call" | "tool_call" | "job" | "sandbox";
  name: string;
  tokensIn: number;
  tokensOut: number;
  costUsd: number;
  durationMs: number;
  meta?: Record<string, unknown>;
}

export interface PackRecord {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  permissions: string[];
  status: "proven" | "experimental" | "unavailable";
  tools: string[];
}

export interface DeviceRecord {
  id: string;
  name: string;
  kind: "browser" | "phone" | "node" | "ide";
  scopes: string[];
  pairedAt: number;
  lastSeenAt?: number;
  revoked: boolean;
  tokenPreview: string;
}

export interface ConnectorRecord {
  id: string;
  name: string;
  kind: "mcp" | "account" | "channel" | "web-helper" | "share";
  enabled: boolean;
  status: "connected" | "not-configured" | "experimental" | "unavailable";
  scopes: string[];
  note: string;
  sharedWith: string[];
}

export interface AgentRole {
  id: string;
  name: string;
  mandate: string;
  modelRoute: RouteName;
  tools: string[];
  skills: string[];
  maxSteps: number;
  escalation: string;
  jobs: string[];
}

export interface UserPreferences {
  depth: Depth;
  access: AccessMode;
  route: RouteName;
  theme: ThemeName;
  reducedMotion: boolean;
  tutor: boolean;
  companion: "nebula" | "sparky" | "vesper";
}

export interface FarConfig {
  identity: { name: string; depth: Depth };
  privacy: { checks: boolean; privateProjects: string[]; keywords: string[]; notice?: string; /** The kept name of a damaged faraday.json. While set, every project is private. */ damaged?: string };
  defaults: { access: AccessMode; route: RouteName; mode: RunMode };
  models: {
    ollamaUrl: string;
    localModel: string;
    /** Per local model (no ":latest"), the kinds of task it thinks first for. A model that is not listed never does. */
    localThinking: Record<string, RunMode[]>;
    /** A faster engine (llama-swap) for one local model. When it can't be used, Ollama takes over. */
    fastEngine: {
      enabled: boolean;
      /** OpenAI-style address. Only this computer. */
      url: string;
      /** The model's name in llama-swap. */
      model: string;
      /** The Ollama model it stands in for (no ":latest"). With another main model it is not used. */
      replaces: string;
      contextWindow: number;
      /** Free card memory it needs to load, in MiB. */
      needsMib: number;
    };
    localContextWindow: number;
    localTimeoutMs: number;
    hostedTimeoutMs: number;
    providers: Array<{
      id: string;
      label: string;
      kind: "openai" | "anthropic";
      baseUrl: string;
      model: string;
      apiKeyEnv: string;
      /** Id of the key in the secret store; the environment variable is the fallback. */
      secretId?: string;
      private: boolean;
    }>;
  };
  search: {
    provider: "duckduckgo" | "searxng" | "none";
    endpoint: string;
  };
  spend: { monthlyCapUsd: number; perRunCapUsd: number };
  channels: { telegramEnabled: boolean; ownerAllowlist: string[] };
  harness: HarnessSettings;
  reach: ReachSettings;
  preferences: UserPreferences;
}

export interface OllamaModelInfo {
  name: string;
  digest?: string;
  size: number;
  parameterSize?: string;
  quantization?: string;
  contextLength?: number;
  capabilities: string[];
  tools: boolean;
}

export interface LocalModelTestResult {
  ok: boolean;
  model: string;
  detail: string;
  latencyMs: number;
  toolCall?: { name: string; arguments: Record<string, unknown> };
  tokensIn?: number;
  tokensOut?: number;
}

export interface OwnerQuestion {
  id: string;
  sessionId: string;
  runId?: string;
  question: string;
  options?: string[];
  status: "pending" | "answered" | "cancelled";
  answer?: string;
  createdAt: number;
  answeredAt?: number;
}

export interface BenchmarkScenarioResult {
  id: string;
  title: string;
  passed: boolean;
  durationMs: number;
  steps: number;
  toolCalls: number;
  toolPassRate: number;
  tokensIn: number;
  tokensOut: number;
  costUsd: number;
  ttftMs?: number;
  model: string;
  error?: string;
  detail?: string;
}

export interface BenchmarkReport {
  id: string;
  at: number;
  model: string;
  modelKind: string;
  scenarios: BenchmarkScenarioResult[];
  passed: number;
  total: number;
  passRate: number;
  avgLatencyMs: number;
  avgTtftMs?: number;
  toolPassRate: number;
  tokensIn: number;
  tokensOut: number;
  costUsd: number;
  fallbackCount?: number;
  aborted?: boolean;
  analysis?: string;
}

export interface RouteExplanation {
  route: RouteName;
  chosen: string;
  kind: "local" | "hosted" | "demo";
  reason: string;
  private: boolean;
}

export interface HealthReport {
  ok: boolean;
  checks: Array<{ id: string; ok: boolean; detail: string; fix?: string }>;
}

export interface AutonomyState {
  stopped: boolean;
  stopFile: string;
}

export interface BootstrapState {
  version: string;
  protocolVersion: number;
  config: FarConfig;
  preferences: UserPreferences;
  workspaces: Workspace[];
  sessions: SessionRecord[];
  runs: RunRecord[];
  approvals: Approval[];
  artifacts: Artifact[];
  checks: CheckRecord[];
  facts: Fact[];
  knowledge: KnowledgeDoc[];
  skills: SkillRecord[];
  jobs: JobRecord[];
  runners: RunnerRecord[];
  lanes: LaneRecord[];
  scoreboard: HelperScore[];
  wrappedApps: WrappedAppInfo[];
  handoffs: HandoffRecord[];
  outbox: OutboxDraft[];
  helpers: HelperInfo[];
  passports: Passport[];
  packs: PackRecord[];
  devices: DeviceRecord[];
  connectors: ConnectorRecord[];
  agents: AgentRole[];
  metrics: MetricEntry[];
  audit: AuditEntry[];
  fenceReceipts: Array<{ id: string; at: number; target: string; summary: string; findings: unknown; reason: string }>;
  events: FaradayEvent[];
  live: { status: string; activeRuns: number; companions: string[] };
  brief: { generatedAt: number; lines: Array<{ label: string; text: string }> };
  routes: RouteExplanation[];
  autonomy: AutonomyState;
  questions: OwnerQuestion[];
  benchmarks: BenchmarkReport[];
  server: { port: number; dataDir: string; sandbox: { backend: string; proven: boolean; detail: string } };
}

export interface RunRequest {
  text: string;
  mode?: RunMode;
  access?: AccessMode;
  confirmFull?: string;
  route?: RouteName;
  skills?: string[];
  /** The owner chose the built-in Demo model for this message. Without it, a turn with no real model stops and says so. */
  allowDemo?: boolean;
  /** Ids of files uploaded with POST /api/attachments that go with this message. */
  attachments?: string[];
}

export type AttachmentKind = "text" | "pdf" | "doc" | "image";

/** A file the owner attached, kept in Faraday's data folder. */
export interface AttachmentMeta {
  id: string;
  name: string;
  kind: AttachmentKind;
  mime: string;
  bytes: number;
  addedAt: number;
  /** Null until a message carries it. */
  sessionId: string | null;
  pages?: number;
  /** Plain words on what was not kept from the file. */
  cut?: string;
  secretsHidden?: boolean;
}

/** What a turn.started event records about each attached file. */
export interface AttachmentRef {
  id: string;
  name: string;
  kind: AttachmentKind;
  bytes: number;
}

export interface RunDefaults {
  mode: RunMode;
  route: RouteName;
  access: AccessMode;
}

// One resolver owns default mode, route and access. Harness settings are the
// source of truth; callers pass only explicit overrides.
export function resolveRunDefaults(
  harness: Pick<HarnessSettings, "defaultMode" | "defaultRoute" | "defaultAccess">,
  input: { mode?: RunMode; route?: RouteName; access?: AccessMode } = {},
): RunDefaults {
  return {
    mode: input.mode ?? harness.defaultMode,
    route: input.route ?? harness.defaultRoute,
    access: input.access ?? harness.defaultAccess,
  };
}

export interface WorkspaceCreateRequest {
  path: string;
  name?: string;
  private?: boolean;
}

// ---------------------------------------------------------------------------
// Small helpers shared by daemon, CLI and tests

export function nowUnix(): number {
  return Math.floor(Date.now() / 1000);
}

export function newId(prefix: string): string {
  // Web Crypto is available in Node 22 and every supported browser.
  const uuid = globalThis.crypto.randomUUID().replace(/-/g, "").slice(0, 16);
  return `${prefix}_${uuid}`;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function asString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

export function asNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

export function asBoolean(value: unknown): boolean | undefined {
  return typeof value === "boolean" ? value : undefined;
}

export function clampText(text: string, max = 4000): string {
  if (text.length <= max) return text;
  return `${text.slice(0, max)}\n… (${text.length - max} more characters)`;
}

export function isAccessMode(value: unknown): value is AccessMode {
  return typeof value === "string" && (ACCESS_MODES as readonly string[]).includes(value);
}

export function isRunMode(value: unknown): value is RunMode {
  return typeof value === "string" && (RUN_MODES as readonly string[]).includes(value);
}

export function isRouteName(value: unknown): value is RouteName {
  return typeof value === "string" && (ROUTES as readonly string[]).includes(value);
}

export function isDepth(value: unknown): value is Depth {
  return typeof value === "string" && (DEPTHS as readonly string[]).includes(value);
}

export function isThemeName(value: unknown): value is ThemeName {
  return typeof value === "string" && (THEMES as readonly string[]).includes(value);
}

// ---------------------------------------------------------------------------
// Harness settings: one source for defaults, limits and option lists. The
// daemon validates every harness patch with validateHarnessPatch; the web form
// builds its controls from the same constants.

export const DEFAULT_HARNESS: HarnessSettings = {
  defaultMode: "build",
  defaultRoute: "auto",
  defaultAccess: "ask",
  maxSteps: 40,
  turnTimeoutMs: 300_000,
  checkinSeconds: 120,
  missionMaxTurns: 8,
  missionMaxMinutes: 30,
  loopMaxIterations: 5,
  loopMaxMinutes: 20,
  compactionThreshold: 0.6,
  helperConcurrency: 2,
  skillAutoLoad: true,
  notifications: true,
  safetyCopy: true,
};

export type HarnessNumberKey = {
  [K in keyof HarnessSettings]-?: HarnessSettings[K] extends number ? K : never;
}[keyof HarnessSettings];

export type HarnessBooleanKey = {
  [K in keyof HarnessSettings]-?: HarnessSettings[K] extends boolean ? K : never;
}[keyof HarnessSettings];

export interface HarnessNumberLimit {
  min: number;
  max: number;
  integer: boolean;
}

export const HARNESS_NUMBER_LIMITS: Record<HarnessNumberKey, HarnessNumberLimit> = {
  maxSteps: { min: 1, max: 60, integer: true },
  turnTimeoutMs: { min: 5_000, max: 1_800_000, integer: true },
  checkinSeconds: { min: 10, max: 86_400, integer: true },
  missionMaxTurns: { min: 1, max: 100, integer: true },
  missionMaxMinutes: { min: 1, max: 1_440, integer: true },
  loopMaxIterations: { min: 1, max: 100, integer: true },
  loopMaxMinutes: { min: 1, max: 1_440, integer: true },
  compactionThreshold: { min: 0.2, max: 0.9, integer: false },
  helperConcurrency: { min: 1, max: 6, integer: true },
};

export const HARNESS_BOOLEAN_KEYS: HarnessBooleanKey[] = ["skillAutoLoad", "notifications", "safetyCopy"];

export const HARNESS_KEYS = Object.keys(DEFAULT_HARNESS) as Array<keyof HarnessSettings>;

/**
 * Checks a harness patch against the allowed options and number ranges.
 * Returns plain-language error messages; an empty list means the patch is valid.
 * Unknown keys are refused rather than silently dropped.
 */
export function validateHarnessPatch(patch: Record<string, unknown>): string[] {
  const errors: string[] = [];
  for (const key of Object.keys(patch)) {
    if (!(HARNESS_KEYS as string[]).includes(key)) errors.push(`Unknown harness setting: ${key}.`);
  }
  for (const key of HARNESS_KEYS) {
    if (!(key in patch)) continue;
    const value = patch[key];
    if (key === "defaultMode") {
      if (!isRunMode(value)) errors.push(`defaultMode must be one of: ${RUN_MODES.join(", ")}.`);
    } else if (key === "defaultRoute") {
      if (!isRouteName(value)) errors.push(`defaultRoute must be one of: ${ROUTES.join(", ")}.`);
    } else if (key === "defaultAccess") {
      if (!isAccessMode(value)) errors.push(`defaultAccess must be one of: ${ACCESS_MODES.join(", ")}.`);
    } else if ((HARNESS_BOOLEAN_KEYS as string[]).includes(key)) {
      if (typeof value !== "boolean") errors.push(`${key} must be true or false.`);
    } else {
      const limit = HARNESS_NUMBER_LIMITS[key as HarnessNumberKey];
      if (typeof value !== "number" || !Number.isFinite(value)) {
        errors.push(`${key} must be a number from ${limit.min} to ${limit.max}.`);
      } else if (value < limit.min || value > limit.max) {
        errors.push(`${key} must be from ${limit.min} to ${limit.max}.`);
      } else if (limit.integer && !Number.isInteger(value)) {
        errors.push(`${key} must be a whole number.`);
      }
    }
  }
  return errors;
}

export function assertNever(value: never): never {
  throw new Error(`Unexpected value: ${String(value)}`);
}

// ---------------------------------------------------------------------------
// Setup wizard (GET /api/setup and the routes under /api/setup/*)
// ---------------------------------------------------------------------------

export interface SetupGpu {
  name: string;
  vendor: "nvidia" | "amd";
  vramMb: number;
}

export interface SetupMachine {
  /** The card models are sized against: NVIDIA, or an AMD card whose memory Linux reports. Else null. */
  gpu: SetupGpu | null;
  /** Graphics that were seen but whose memory Faraday can't use for estimates. Left out when nothing was seen. */
  otherGraphics?: "nvidia" | "amd" | "intel" | "apple";
  ramMb: number;
  /** Free space on the disk that holds Ollama models (OLLAMA_MODELS, else the home folder). */
  freeDiskMb: number;
  checkedAt: number;
}

/**
 * What a model can do here. Estimates (should_run, slow, wont_fit) come from size and RAM/VRAM. slow means it is
 * bigger than the graphics card, so part of it would run from normal memory.
 * Measured states come from a real load (runs_great, runs, wont_run) or a tool probe (no_tools).
 */
export type SetupFit = "runs_great" | "runs" | "should_run" | "slow" | "wont_fit" | "wont_run" | "no_tools";

/** A measured fact about one installed model, keyed by Ollama digest. Estimates are never stored. */
export interface ModelFitRecord {
  digest: string;
  fit: Exclude<SetupFit, "should_run" | "slow" | "wont_fit">;
  detail: string;
  at: number;
}

export interface SetupModel {
  name: string;
  digest: string;
  sizeMb: number;
  parameterSize?: string;
  quantization?: string;
  contextLength?: number;
  capabilities: string[];
  tools: boolean;
  fit: SetupFit;
  /** true when fit comes from a real load or probe, false when it is only an estimate. */
  measured: boolean;
  detail: string;
}

/** A Hugging Face GGUF model from a known maker that the machine is estimated to run. Found only after an explicit discover request. */
export interface SetupCandidate {
  repo: string;
  quant: string;
  sizeMb: number;
  /** Who made the model. */
  publisher: string;
  /** Who converted it to GGUF, when that was not the maker. */
  packager?: string;
  license?: string;
  images: boolean;
  fit: "should_run";
  detail: string;
}

/** A known model in the Ollama library that setup offers to someone who has none. */
export interface SetupStarter {
  name: string;
  /** Download size, rounded, as listed by Ollama. */
  sizeMb: number;
  note: string;
  fit: "should_run" | "slow" | "wont_fit";
  detail: string;
  /** The one to begin with on this computer. At most one has it. */
  recommended: boolean;
}

/** One entry of the built-in list of models worth trying. */
export interface SetupSuggestion extends SetupStarter {
  publisher: string;
  license: string;
  installed: boolean;
}

export type SetupPullStatus = "idle" | "running" | "done" | "failed" | "cancelled";

export interface SetupPullState {
  status: SetupPullStatus;
  repo?: string;
  quant?: string;
  /** Ollama model name the pull writes, e.g. hf.co/owner/repo:Q4_K_M */
  model?: string;
  completedMb?: number;
  totalMb?: number;
  message?: string;
  startedAt?: number;
  finishedAt?: number;
}

export type SetupCategory = "bugs" | "code" | "tools" | "instructions";

/** One finished graded task for one installed model. Results from another digest are stale. */
export interface ModelBenchRecord {
  digest: string;
  model: string;
  mode: "quick" | "full";
  taskId: string;
  category: SetupCategory;
  /** 1-based run index: quick has run 1, full has runs 1 to 3. */
  run: number;
  passed: boolean;
  seconds: number;
  tokensPerSec?: number;
  detail: string;
  at: number;
  /** "error" when the task failed for infrastructure reasons (executor threw, another model ran, cancelled). Not scored. Absent means ok. */
  status?: "ok" | "error";
}

export interface SetupJobState {
  status: "idle" | "running" | "done" | "cancelled" | "failed";
  mode?: "quick" | "full";
  models: string[];
  total: number;
  completed: number;
  /** The model being tested. title says what it is doing, such as "Loading the model" or a task title. */
  current?: { model: string; taskId?: string; title: string; run?: number };
  message?: string;
  startedAt?: number;
  finishedAt?: number;
}

export interface SetupCategoryScore {
  category: SetupCategory;
  passed: number;
  total: number;
  /** 0 to 5 stars from the pass rate; null when there are no scored results in this category. */
  stars: number | null;
  medianSeconds: number | null;
  medianTokensPerSec: number | null;
  /** Tasks that failed for infrastructure reasons. They are excluded from every number above. */
  notCounted: number;
}

export interface SetupModelScore {
  name: string;
  digest: string;
  /** Mode the numbers come from: full when a full run exists for this digest, otherwise quick. */
  mode: "quick" | "full" | null;
  /** Median wall-clock seconds over every task run counted in this model's mode. */
  medianSeconds: number | null;
  /** Median tokens per second over every counted run that reported tokens. */
  medianTokensPerSec: number | null;
  categories: Record<SetupCategory, SetupCategoryScore>;
  /** Results saved under an older digest of the same name. They are not counted. */
  staleResults: number;
  /** The counted runs that failed, with the reason. */
  failures: Array<{ title: string; category: SetupCategory; run: number; detail: string }>;
}

export interface SetupRecommendation {
  category: SetupCategory;
  /** null when no model passed any task in this category. */
  model: string | null;
  digest: string | null;
  passed: number;
  total: number;
  medianSeconds: number | null;
}

export interface SetupResults {
  models: SetupModelScore[];
  recommendations: Record<SetupCategory, SetupRecommendation>;
}

/** GET /api/setup */
export interface SetupState {
  machine: SetupMachine;
  /** Installed chat models with fit. Empty when Ollama did not answer (see ollamaError). */
  models: SetupModel[];
  ollamaError?: string;
  /** The model Faraday answers with, and whether Ollama has it. */
  mainModel: { name: string; installed: boolean };
  starters: SetupStarter[];
  suggestions: SetupSuggestion[];
  sandbox: { proven: boolean; detail: string; fix: string | null };
  job: SetupJobState;
  pull: SetupPullState;
  results: SetupResults;
  /** true when the owner has not dismissed setup and has no chat with a message yet. */
  firstRun: boolean;
  dismissed: boolean;
}

/** POST /api/setup/bench */
export interface SetupBenchRequest {
  models: string[];
  mode: "quick" | "full";
  /** Drops saved results for these models and mode first. Default false resumes unfinished runs. */
  fresh?: boolean;
}

/** POST /api/setup/bench and POST /api/setup/bench/cancel both respond with SetupJobState. */

/** POST /api/setup/discover (no body) */
export interface SetupDiscoverResponse {
  machine: SetupMachine;
  candidates: SetupCandidate[];
  /** true when part of the search did not answer. */
  partial: boolean;
}

/** POST /api/setup/pull */
export interface SetupPullRequest {
  repo: string;
  quant: string;
}

/** POST /api/setup/pull and POST /api/setup/pull/cancel both respond with SetupPullState. */

/** POST /api/setup/dismiss (no body) */
export interface SetupDismissResponse {
  dismissed: true;
}

/** Any failed /api/setup call, sent with 400, 409 or 502. */
export interface SetupErrorResponse {
  ok: false;
  error: string;
}

export * from "./plan.ts";

/** Tools that take any shell text. A yes to one command says nothing about the next, so it is never kept for a project. */
export const SHELL_TOOLS: ReadonlySet<string> = new Set(["run_command", "run_check", "run_background"]);
