import { copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, statSync, statfsSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { clampText, nowUnix } from "@faraday/protocol";
import type { BenchmarkReport, HealthReport, JobRecord } from "@faraday/protocol";
import { probeSandbox, sandboxFix, sysInfo } from "@faraday/sys";
import { ConfigStore } from "./config.ts";
import { FENCE_CANARIES, classifyForLeaving } from "./fence.ts";
import { OllamaAdapter } from "./models.ts";
import { fastEngineFor, listFastModels } from "./fastEngine.ts";
import { thinkingFor } from "./thinking.ts";
import { PassportStore } from "./passports.ts";
import { MONITOR_PROMPT, runBenchmarkSuite } from "./benchmark.ts";
import type { BenchmarkOptions } from "./benchmark.ts";
import { bindCtx, isDir, readMaybe } from "./serviceTypes.ts";
import { readJson } from "./registry.ts";
import type { RegistryContext } from "./registry.ts";
import type { createConnectionsApi } from "./connections.ts";
import type { FaradayService } from "./service.ts";
import { newId } from "@faraday/protocol";
import type { Artifact, RunRecord } from "@faraday/protocol";
import type { TurnHandle, TurnResult } from "./serviceTypes.ts";
import type { createSessionsApi } from "./sessions.ts";

export interface OpsContext extends RegistryContext {
  /** The whole service, which the benchmark suite drives. Same object as this in the class. */
  readonly service: FaradayService;
  /** Live read of the sessions namespace, which is built after this context. */
  readonly sessions: ReturnType<typeof createSessionsApi>;
  /** Stays on the class. Passed as a closure so the event sequence is unchanged. */
  emitEvent: FaradayService["emitEvent"];
  /** Stays on the class. */
  addArtifact: (sessionId: string, runId: string | undefined, kind: Artifact["kind"], title: string, body: string) => Artifact;
  /** Stays on the class. */
  resolveRunWaiters: (result: TurnResult) => void;
  readonly config: ConfigStore;
  readonly passports: PassportStore;
  readonly dataDir: string;
  /** Live read of the connections namespace, which is built after this context. */
  readonly connections: ReturnType<typeof createConnectionsApi>;
  autonomyState: FaradayService["autonomyState"];
  /** Scheduler methods, reached through the scheduler namespace. */
  createJob: FaradayService["scheduler"]["createJob"];
  updateJob: FaradayService["scheduler"]["updateJob"];
}

export async function opsCheck(ctx: OpsContext, workspaceId?: string): Promise<{ ok: boolean; at: number; checks: Array<{ id: string; ok: boolean; detail: string }> }> {
  const checks: Array<{ id: string; ok: boolean; detail: string }> = [];
  const sandbox = await probeSandbox();
  checks.push({ id: "sandbox", ok: sandbox.proven, detail: sandbox.detail });
  try {
    const stats = statfsSync(ctx.dataDir);
    const freeGb = (Number(stats.bavail) * Number(stats.bsize)) / 1024 ** 3;
    checks.push({ id: "disk", ok: freeGb > 0.2, detail: `${freeGb.toFixed(1)} GB free in the data disk` });
  } catch {
    checks.push({ id: "disk", ok: false, detail: "Could not read disk space." });
  }
  const sys = await sysInfo();
  checks.push({ id: "machine", ok: true, detail: `${sys.platform} ${sys.arch}, ${sys.cpus} CPUs, ${sys.memoryGb} GB RAM` });
  const workspaces = workspaceId ? ctx.store.listWorkspaces().filter((w) => w.id === workspaceId) : ctx.store.listWorkspaces();
  for (const workspace of workspaces) {
    checks.push({ id: `workspace:${workspace.name}`, ok: isDir(workspace.path), detail: isDir(workspace.path) ? workspace.path : "Folder is missing" });
  }
  const checksResult = { ok: checks.every((c) => c.ok), at: nowUnix(), checks };
  ctx.store.appendAudit("ops.check", `Health sweep: ${checksResult.ok ? "ok" : "findings"} (${checks.filter((c) => c.ok).length}/${checks.length})`, {});
  return checksResult;
}

export interface OpsBackupOptions {
  /** Number of newest Faraday-created backup files to keep in the backups folder. */
  keep?: number;
}

const BACKUP_FILE_RE = /^faraday-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-\d{3}Z\.db$/;

export function opsBackup(
  ctx: OpsContext,
  options: OpsBackupOptions = {},
): { ok: boolean; path: string; bytes: number; at: number; integrityOk: boolean; pruned: string[]; walBusy?: boolean } {
  const backupsDir = join(ctx.dataDir, "backups");
  mkdirSync(backupsDir, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const dest = join(backupsDir, `faraday-${stamp}.db`);
  let walBusy = false;
  try {
    const checkpoint = ctx.store.db.prepare("PRAGMA wal_checkpoint(TRUNCATE)").get() as { busy?: number } | undefined;
    if (checkpoint && checkpoint.busy !== 0) {
      walBusy = true;
    }
  } catch {
    walBusy = true;
  }
  copyFileSync(join(ctx.dataDir, "faraday.db"), dest);
  const size = statSync(dest).size;
  let integrityOk = false;
  let checkDb: DatabaseSync | undefined;
  try {
    checkDb = new DatabaseSync(dest, { readOnly: true });
    const row = checkDb.prepare("PRAGMA integrity_check").get() as { integrity_check?: string } | undefined;
    integrityOk = row?.integrity_check === "ok";
  } catch {
    integrityOk = false;
  } finally {
    try {
      checkDb?.close();
    } catch {
      // ignore close errors
    }
  }
  const pruned: string[] = [];
  if (integrityOk && typeof options.keep === "number" && Number.isFinite(options.keep) && options.keep >= 1) {
    const keepCount = Math.floor(options.keep);
    const candidates = readdirSync(backupsDir)
      .filter((name) => BACKUP_FILE_RE.test(name))
      .sort()
      .reverse();
    for (const name of candidates.slice(keepCount)) {
      const target = join(backupsDir, name);
      try {
        unlinkSync(target);
        pruned.push(target);
      } catch {
        // ignore deletion failures for individual old backups
      }
    }
  }
  ctx.audit("ops.backup", `Created backup ${dest}`, { data: { bytes: size, integrityOk, prunedCount: pruned.length, ...(walBusy ? { walBusy } : {}) } });
  return { ok: integrityOk, path: dest, bytes: size, at: nowUnix(), integrityOk, pruned, ...(walBusy ? { walBusy } : {}) };
}

export function opsWatchman(ctx: OpsContext, workspaceId?: string): { ok: boolean; findings: Array<{ path: string; rule: string; sample: string }>; checked: number } {
  const workspaces = workspaceId ? ctx.store.listWorkspaces().filter((w) => w.id === workspaceId) : ctx.store.listWorkspaces();
  const findings: Array<{ path: string; rule: string; sample: string }> = [];
  let checked = 0;
  for (const workspace of workspaces.slice(0, 1)) {
    // Deterministic local scan: walk a few text files and classify them.
    const files: string[] = [];
    const walk = (dir: string, depth: number): void => {
      if (depth > 3 || files.length > 80) return;
      let entries: string[] = [];
      try {
        entries = readdirSync(dir);
      } catch {
        return;
      }
      for (const entry of entries) {
        if (entry === "node_modules" || entry === ".git" || entry === "dist") continue;
        const full = join(dir, entry);
        try {
          const stat = statSync(full);
          if (stat.isDirectory()) walk(full, depth + 1);
          else if (stat.isFile() && stat.size < 120_000) files.push(full);
        } catch {
          // ignore
        }
      }
    };
    walk(workspace.path, 0);
    for (const file of files) {
      checked++;
      const content = readMaybe(file);
      if (!content) continue;
      const fence = classifyForLeaving({ text: content });
      for (const finding of fence.findings) {
        if (finding.kind === "secret") findings.push({ path: file, rule: finding.rule, sample: finding.sample });
      }
    }
  }
  ctx.audit("ops.watchman", `File check looked at ${checked} file(s) and found ${findings.length} issue(s)`, {});
  return { ok: findings.length === 0, findings, checked };
}

export function runBenchmark(ctx: OpsContext, options: BenchmarkOptions = {}): Promise<BenchmarkReport> {
  return runBenchmarkSuite(ctx.service, options);
}

export async function runMonitor(ctx: OpsContext, options: BenchmarkOptions = {}): Promise<{ at: number; healthOk: boolean; benchmark: BenchmarkReport; summary: string }> {
  const health = await opsCheck(ctx);
  const benchmark = await runBenchmark(ctx, { ...options, includeUi: options.includeUi ?? false });
  const at = nowUnix();
  const summary = `Monitor: health ${health.ok ? "ok" : "findings"} (${health.checks.filter((c) => c.ok).length}/${health.checks.length}); benchmark ${benchmark.passed}/${benchmark.total} passed (${Math.round(benchmark.passRate * 100)}%) with ${benchmark.model}.`;
  ctx.store.setMeta(
    "last_monitor",
    JSON.stringify({
      at,
      healthOk: health.ok,
      checks: health.checks.length,
      checksOk: health.checks.filter((c) => c.ok).length,
      benchmarkId: benchmark.id,
      passed: benchmark.passed,
      total: benchmark.total,
      passRate: benchmark.passRate,
      model: benchmark.model,
      summary,
    }),
  );
  ctx.audit("harness.monitor", summary, { data: { benchmarkId: benchmark.id, healthOk: health.ok } });
  return { at, healthOk: health.ok, benchmark, summary };
}

export function installMonitorJob(ctx: OpsContext, schedule?: unknown): JobRecord {
  const existing = ctx.store.listJobs().find((job) => job.prompt.trim() === MONITOR_PROMPT);
  if (existing) {
    const patch = { enabled: true } as Partial<JobRecord> & { schedule?: unknown };
    if (schedule !== undefined && schedule !== null) (patch as { schedule?: unknown }).schedule = schedule;
    const updated = ctx.updateJob(existing.id, patch);
    ctx.audit("harness.monitor.install", `Updated monitor job ${updated.id}`, { data: { jobId: updated.id } });
    return updated;
  }
  const job = ctx.createJob({
    title: "Harness monitor",
    prompt: MONITOR_PROMPT,
    workspaceId: ctx.store.listWorkspaces()[0]?.id,
    schedule: schedule ?? { kind: "every", minutes: 240 },
    access: "ask",
    route: "private",
    mode: "ask",
  });
  ctx.audit("harness.monitor.install", `Installed monitor job ${job.id}`, { data: { jobId: job.id } });
  return job;
}

export function monitorReport(ctx: OpsContext): string {
  const latest = ctx.store.listBenchmarks(1)[0];
  const monitor = readJson<{ summary?: string; at?: number } | null>(ctx, "last_monitor", null);
  const jobs = ctx.store.listJobs().filter((job) => job.enabled && job.prompt.trim() === MONITOR_PROMPT);
  const lines: string[] = [];
  lines.push(monitor?.summary ? `Last monitor (${monitor.at ? new Date(monitor.at * 1000).toISOString() : "unknown"}): ${monitor.summary}` : "No monitor has run yet. Run: faraday automate monitor --run");
  lines.push(jobs.length > 0 ? `Monitor schedule: ${jobs.map((job) => `${job.id} next ${job.nextRunAt ? new Date(job.nextRunAt * 1000).toISOString() : "not scheduled"}`).join(", ")}` : "No scheduled monitor job. Install with: faraday automate monitor --install");
  if (latest) {
    lines.push(`Latest benchmark: ${latest.id} · ${latest.model} · ${latest.passed}/${latest.total} passed · avg ${latest.avgLatencyMs} ms${latest.avgTtftMs !== undefined ? ` · TTFT ${latest.avgTtftMs} ms` : ""}`);
    for (const scenario of latest.scenarios) lines.push(`- [${scenario.passed ? "PASS" : "FAIL"}] ${scenario.id}: ${clampText(scenario.detail ?? scenario.error ?? "", 200)}`);
  } else {
    lines.push("No benchmark has run yet. Run: faraday fleet benchmark");
  }
  return lines.join("\n");
}

export async function health(ctx: OpsContext): Promise<HealthReport> {
  const checks: Array<{ id: string; ok: boolean; detail: string; fix?: string }> = [];
  checks.push({ id: "node", ok: Number(process.versions.node.split(".")[0]) >= 22, detail: `Node ${process.version}` });
  checks.push({
    id: "data-dir",
    ok: isDir(ctx.dataDir),
    detail: ctx.dataDir,
    fix: "Check folder permissions and run again.",
  });
  const sandbox = await probeSandbox(true);
  checks.push({
    id: "sandbox",
    ok: sandbox.proven,
    detail: sandbox.detail,
    fix: sandbox.proven ? undefined : `${sandboxFix(sandbox) ?? "Faraday has no sandbox for this system yet."} Automatic command running stays off until the safety test passes.`,
  });
  const fence = classifyForLeaving({ text: FENCE_CANARIES[0].text, keywords: ctx.config.config.privacy.keywords });
  checks.push({ id: "cloud-fence", ok: fence.blocked, detail: fence.blocked ? "Canary secret was blocked." : "Canary secret was not blocked." });
  const demo = ctx.passports.get("model", "faraday-demo");
  checks.push({ id: "demo-model", ok: demo?.status === "proven", detail: demo?.reason ?? "The Demo model has not been proved." });
  const models = ctx.config.config.models;
  const ollama = new OllamaAdapter(models.ollamaUrl, models.localModel, {
    contextWindow: models.localContextWindow,
    timeoutMs: models.localTimeoutMs,
  });
  const localOk = await ollama.available();
  const localPassport = ctx.passports.get("model", `ollama:${models.localModel}`);
  checks.push({
    id: "local-model",
    ok: localOk,
    detail: localOk
      ? `Ollama at ${models.ollamaUrl} has ${models.localModel} installed (thinks first for: ${thinkingFor(models, models.localModel).join(", ") || "nothing"}, context=${models.localContextWindow}). Tool-call passport: ${localPassport?.status ?? "not tested"}.`
      : `Ollama at ${models.ollamaUrl} did not answer or does not have ${models.localModel} installed.`,
    fix: localOk ? undefined : `Start Ollama. Then get the model with "ollama pull ${models.localModel}", or choose one you have with "faraday fleet set-local NAME".`,
  });
  const fast = fastEngineFor(models, models.localModel);
  if (fast) {
    const offered = await listFastModels(fast.url);
    const ok = offered?.includes(fast.model) === true;
    checks.push({
      id: "fast-engine",
      ok,
      detail: ok ? `llama-swap at ${fast.url} offers ${fast.model}. Ollama takes over when it can't be used.` : `llama-swap at ${fast.url} ${offered ? `does not have ${fast.model}` : "did not answer"}. Ollama is used meanwhile.`,
      fix: ok ? undefined : "Start llama-swap, or switch the faster engine off under Connect, Local model.",
    });
  }
  const helpers = ctx.connections.listHelpers();
  const installed = helpers.filter((helper) => helper.installed).length;
  const usable = helpers.filter((helper) => helper.canDelegate).length;
  checks.push({ id: "helpers", ok: true, detail: `${installed} external helper CLI(s) detected on PATH; ${usable} proved for delegation.` });
  return { ok: checks.every((c) => c.ok), checks };
}

export function readGoals(ctx: OpsContext): { path: string; exists: boolean; text: string } {
  const candidates = [process.env.FARADAY_GOALS_FILE, join(ctx.dataDir, "FARADAY-GOALS.md"), join(process.cwd(), "FARADAY-GOALS.md")].filter(
    (p): p is string => Boolean(p),
  );
  for (const path of candidates) {
    if (existsSync(path)) {
      return { path, exists: true, text: readFileSync(path, "utf8") };
    }
  }
  return { path: candidates[1] ?? join(ctx.dataDir, "FARADAY-GOALS.md"), exists: false, text: "" };
}

export function brief(ctx: OpsContext): { generatedAt: number; lines: Array<{ label: string; text: string }> } {
  const pending = ctx.store.listApprovals("pending");
  const pendingQuestions = ctx.store.listQuestions(60).filter((question) => question.status === "pending");
  const monitor = readJson<{ summary?: string; at?: number } | null>(ctx, "last_monitor", null);
  const jobs = ctx.store.listJobs().filter((job) => job.enabled);
  const drafts = ctx.store.listDrafts().filter((d) => d.status === "draft");
  const activeRuns = ctx.store.listRuns(50).filter((r) => !["done", "failed", "cancelled"].includes(r.status));
  const facts = ctx.store.listFacts(100);
  const lines: Array<{ label: string; text: string }> = [];
  lines.push({
    label: "Waiting for you",
    text:
      pending.length > 0 || pendingQuestions.length > 0
        ? [
            pending.length > 0 ? `${pending.length} approval(s) waiting. Open Today to review them.` : "",
            pendingQuestions.length > 0 ? `${pendingQuestions.length} question(s) waiting for your answer in Work.` : "",
          ]
            .filter(Boolean)
            .join(" ")
        : "Nothing is waiting for approval.",
  });
  lines.push({
    label: "Live now",
    text: activeRuns.length > 0 ? `${activeRuns.length} run(s) in progress or waiting.` : "No agent is running.",
  });
  const stopped = ctx.autonomyState().stopped;
  lines.push({
    label: "Automations",
    text: stopped
      ? `STOP is on. ${jobs.length} enabled job(s) will not start until you resume. ${drafts.length} draft(s) in the outbox.`
      : jobs.length > 0
        ? `${jobs.length} enabled job(s). ${drafts.length} draft(s) in the outbox.`
        : `No jobs scheduled. ${drafts.length} draft(s) in the outbox.`,
  });
  lines.push({
    label: "Monitor",
    text: monitor?.summary ?? "No health monitor has run yet.",
  });
  lines.push({
    label: "Memory",
    text: `${facts.length} saved fact(s). Accounts are read-only and none are connected yet.`,
  });
  return { generatedAt: nowUnix(), lines };
}

export function startMonitorRun(ctx: OpsContext, job: JobRecord): TurnHandle {
  const workspaceId = job.workspaceId || ctx.store.listWorkspaces()[0]?.id;
  if (!workspaceId) throw new Error("Add a workspace before running a monitor job.");
  const session = ctx.sessions.createSession(workspaceId, `Monitor: ${job.title}`);
  const runId = newId("run");
  const run: RunRecord = {
    id: runId,
    sessionId: session.id,
    workspaceId,
    status: "acting",
    mode: "ask",
    access: "ask",
    route: "private",
    model: "harness-monitor",
    prompt: job.prompt,
    startedAt: nowUnix(),
  };
  ctx.store.createRun(run);
  ctx.emitEvent(session.id, runId, "turn.started", { prompt: job.prompt, mode: "ask", access: "ask", route: "private" });
  ctx.store.updateJob(job.id, { lastRunAt: nowUnix(), lastStatus: "running", lastSessionId: session.id });
  ctx.audit("job.run", `Started monitor job "${job.title}"`, { sessionId: session.id, runId });
  void (async () => {
    try {
      const result = await runMonitor(ctx, { includeUi: process.env.FARADAY_MONITOR_UI === "1" });
      const body = [
        result.summary,
        "",
        ...result.benchmark.scenarios.map((scenario) => `- [${scenario.passed ? "PASS" : "FAIL"}] ${scenario.id}: ${scenario.detail ?? scenario.error ?? ""}`),
      ].join("\n");
      ctx.addArtifact(session.id, runId, "report", "Harness monitor report", clampText(body, 20_000));
      ctx.emitEvent(session.id, runId, "note", { kind: "monitor", text: result.summary, benchmarkId: result.benchmark.id, healthOk: result.healthOk });
      ctx.emitEvent(session.id, runId, "assistant.message", { text: result.summary, model: "harness-monitor", kind: "local" });
      ctx.store.updateRun(runId, { status: "done", finishedAt: nowUnix() });
      ctx.store.updateSession(session.id, { lastMessage: result.summary.slice(0, 160), bumpTurn: true });
      ctx.store.updateJob(job.id, { lastStatus: `ok ${result.benchmark.passed}/${result.benchmark.total}` });
      ctx.emitEvent(session.id, runId, "turn.finished", { status: "done", text: result.summary, model: "harness-monitor", steps: 1, costUsd: 0 });
      ctx.emitEvent(session.id, runId, "receipt.issued", { runId, summary: "Harness monitor finished", steps: 1, costUsd: 0 });
      ctx.resolveRunWaiters({ runId, sessionId: session.id, status: "done", text: result.summary });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      ctx.store.updateRun(runId, { status: "failed", error: message, finishedAt: nowUnix() });
      ctx.emitEvent(session.id, runId, "turn.failed", { error: message });
      ctx.store.updateJob(job.id, { lastStatus: `failed: ${message.slice(0, 120)}` });
      ctx.audit("run.failed", message, { sessionId: session.id, runId });
      ctx.resolveRunWaiters({ runId, sessionId: session.id, status: "failed", text: "", error: message });
    }
  })();
  return { runId, sessionId: session.id };
}

/** The service.ops namespace: bound to the service context, so callers pass no ctx. */
export function createOpsApi(ctx: OpsContext) {
  return {
    opsCheck: bindCtx(ctx, opsCheck),
    opsBackup: bindCtx(ctx, opsBackup),
    opsWatchman: bindCtx(ctx, opsWatchman),
    runBenchmark: bindCtx(ctx, runBenchmark),
    runMonitor: bindCtx(ctx, runMonitor),
    installMonitorJob: bindCtx(ctx, installMonitorJob),
    monitorReport: bindCtx(ctx, monitorReport),
    health: bindCtx(ctx, health),
    readGoals: bindCtx(ctx, readGoals),
    brief: bindCtx(ctx, brief),
    startMonitorRun: bindCtx(ctx, startMonitorRun),
  };
}