// Runs the graded tasks for chosen models, one job at a time. Each task runs through the real agent loop on a
// throwaway FaradayService and a temp workspace. Results are saved as each task finishes, so a job can resume.

import { withOllama } from "../fastEngine.ts";
import { lstat, mkdtemp, mkdir, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { clampText } from "@faraday/protocol";
import type { FarConfig, SetupJobState } from "@faraday/protocol";
import { probeSandbox, runSandboxedCommand } from "@faraday/sys";
import type { Store } from "../store.ts";
import { measureLoaded, probeToolCall, readLoaded } from "./models.ts";
import { BENCH_TASKS, type BenchTask } from "./tasks.ts";

export type BenchMode = "quick" | "full";
/** quick: one run per task. full: three runs per task. */
export const RUNS: Record<BenchMode, number> = { quick: 1, full: 3 };
export const TASK_TIMEOUT_MS: Record<BenchMode, number> = { quick: 180_000, full: 300_000 };
const CHECK_TIMEOUT_MS = 30_000;
const LOAD_TIMEOUT_MS = 300_000;
/** Prefix of each benchmark temp folder. The startup sweep removes leftovers that share it. */
export const BENCH_TEMP_PREFIX = "faraday-setup-bench-";
const BENCH_TEMP_MAX_AGE_MS = 60 * 60 * 1000;
/** Shown when the sandbox is not proven. Nothing is loaded or run in that case. */
export const SANDBOX_REFUSAL = "The benchmark needs the Faraday sandbox, and it isn't working on this computer. Nothing was run.";

export interface BenchModelRef {
  name: string;
  digest: string;
}

export interface TaskContext {
  model: string;
  mode: BenchMode;
  timeoutMs: number;
  /** Aborted when the owner cancels or the daemon closes. */
  signal: AbortSignal;
  /** True only when the bubblewrap sandbox is proven, so model-written code runs isolated. */
  sandboxed: boolean;
}

export interface TaskOutcome {
  passed: boolean;
  seconds: number;
  tokensPerSec?: number;
  detail: string;
  /** "error" for infrastructure failures: the task is not scored and runs again on resume. */
  status?: "ok" | "error";
}

export type TaskExecutor = (task: BenchTask, ctx: TaskContext) => Promise<TaskOutcome>;

export interface SetupRunnerDeps {
  store: Store;
  /** Read at each use, so a changed Ollama URL in Settings applies to the next task. */
  ollamaUrl: string | (() => string);
  /** Chat runs in progress on the daemon. A benchmark refuses to start while this is above zero. */
  activeChatRuns: () => number;
  executeTask: TaskExecutor;
  sandboxProven?: () => Promise<boolean>;
  takeTurn?: (model: string, signal: AbortSignal) => Promise<unknown>;
  tasks?: BenchTask[];
  now?: () => number;
}

type LoadOutcome = "ok" | "wont_run" | "no_tools" | "stopped";

function resultKey(digest: string, mode: BenchMode, taskId: string, run: number): string {
  return `${digest}|${mode}|${taskId}|${run}`;
}

async function unloadModel(ollamaUrl: string, model: string): Promise<void> {
  try {
    await fetch(`${ollamaUrl.replace(/\/$/, "")}/api/generate`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ model, keep_alive: 0 }),
      signal: AbortSignal.timeout(30_000),
    });
  } catch {
    // Unloading is best effort; Ollama also unloads idle models on its own.
  }
}

export class SetupRunner {
  private job: SetupJobState = { status: "idle", models: [], total: 0, completed: 0 };
  private controller: AbortController | null = null;
  private running: Promise<void> | null = null;
  private readonly deps: SetupRunnerDeps;
  private readonly ollamaUrl: () => string;

  constructor(deps: SetupRunnerDeps) {
    this.deps = deps;
    this.ollamaUrl = typeof deps.ollamaUrl === "string" ? () => deps.ollamaUrl as string : deps.ollamaUrl;
  }

  state(): SetupJobState {
    return { ...this.job, models: [...this.job.models], current: this.job.current ? { ...this.job.current } : undefined };
  }

  start(input: { models: BenchModelRef[]; mode: BenchMode; fresh?: boolean }): SetupJobState {
    if (this.job.status === "running") throw new Error("A benchmark is already running.");
    if (this.deps.activeChatRuns() > 0) {
      throw new Error("A chat run is in progress. Wait for it to finish or stop it, then run the benchmark.");
    }
    if (input.models.length === 0) throw new Error("Choose at least one model to test.");
    const tasks = this.deps.tasks ?? BENCH_TASKS;
    const now = this.deps.now ?? Date.now;
    if (input.fresh) {
      for (const model of input.models) this.deps.store.deleteModelBench(model.digest, input.mode);
    }
    this.controller = new AbortController();
    this.job = {
      status: "running",
      mode: input.mode,
      models: input.models.map((m) => m.name),
      total: input.models.length * tasks.length * RUNS[input.mode],
      completed: 0,
      startedAt: now(),
    };
    this.running = this.execute(input.models, input.mode, tasks, this.controller.signal);
    return this.state();
  }

  /** Stops after the current task. Finished results stay saved. */
  cancel(): SetupJobState {
    if (this.job.status === "running") {
      this.controller?.abort();
      this.job = { ...this.job, message: "Stopping after the current task." };
    }
    return this.state();
  }

  close(): void {
    this.controller?.abort();
  }

  isRunning(): boolean {
    return this.job.status === "running";
  }

  /** Resolves when no job is running. Tests and shutdown use it. */
  async whenIdle(): Promise<void> {
    await this.running;
  }

  private async loadAndMeasure(model: BenchModelRef, now: number, signal: AbortSignal): Promise<LoadOutcome> {
    try {
      await this.deps.takeTurn?.(model.name, signal);
      // This loads the model in Ollama directly, so the faster engine lets go first.
      await withOllama(signal, async () => undefined, model.name);
      const res = await fetch(`${this.ollamaUrl().replace(/\/$/, "")}/api/generate`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ model: model.name, stream: false, keep_alive: "10m" }),
        signal: AbortSignal.any([signal, AbortSignal.timeout(LOAD_TIMEOUT_MS)]),
      });
      if (!res.ok) throw new Error(`Ollama returned HTTP ${res.status}.`);
    } catch (error) {
      // A stop during load is not a verdict on the model, so nothing is recorded.
      if (signal.aborted) return "stopped";
      const detail = `Ollama could not load it: ${error instanceof Error ? error.message : String(error)}`;
      this.deps.store.setModelFit({ digest: model.digest, fit: "wont_run", detail, at: now });
      return "wont_run";
    }
    try {
      const entry = (await readLoaded(this.ollamaUrl())).find((e) => e.name === model.name || (e.digest !== undefined && e.digest === model.digest));
      if (entry) this.deps.store.setModelFit({ digest: model.digest, ...measureLoaded(entry), at: now });
    } catch {
      // Measurement is optional; the load itself succeeded.
    }
    const probe = await probeToolCall(this.ollamaUrl(), model.name);
    if (!probe.ok) {
      this.deps.store.setModelFit({ digest: model.digest, fit: "no_tools", detail: probe.detail, at: now });
      return "no_tools";
    }
    return "ok";
  }

  private async execute(models: BenchModelRef[], mode: BenchMode, tasks: BenchTask[], signal: AbortSignal): Promise<void> {
    const now = this.deps.now ?? Date.now;
    const runs = RUNS[mode];
    const sandboxed = await (this.deps.sandboxProven ?? (async () => (await probeSandbox()).proven))().catch(() => false);
    // Refuse before anything loads or runs. Model-written code never runs outside the sandbox.
    if (!sandboxed) {
      this.job = { ...this.job, status: "failed", current: undefined, message: SANDBOX_REFUSAL, finishedAt: now() };
      this.controller = null;
      this.running = null;
      return;
    }
    // Error rows are not results, so they are not in this set and run again.
    const done = new Set(this.deps.store.listModelBench().filter((r) => r.status !== "error").map((r) => resultKey(r.digest, r.mode, r.taskId, r.run)));
    try {
      for (const model of models) {
        if (signal.aborted) break;
        // Shown from the start, so a slow load has a name and a Cancel button, and a model that fails the tool check still shows its name.
        this.job = { ...this.job, current: { model: model.name, title: "Loading the model" } };
        // Unload in finally: a model that loaded but failed the tool probe must not stay in VRAM for the next one.
        try {
          const outcome = await this.loadAndMeasure(model, now(), signal);
          if (outcome === "stopped") break;
          if (outcome !== "ok") {
            // Skipped tasks were never run, so they come off the total.
            this.job = { ...this.job, total: this.job.total - tasks.length * runs };
            continue;
          }
          for (let run = 1; run <= runs; run++) {
            for (const task of tasks) {
              if (signal.aborted) break;
              this.job = { ...this.job, current: { model: model.name, taskId: task.id, title: task.title, run } };
              if (done.has(resultKey(model.digest, mode, task.id, run))) {
                this.job = { ...this.job, completed: this.job.completed + 1 };
                continue;
              }
              let result: TaskOutcome;
              try {
                result = await this.deps.executeTask(task, { model: model.name, mode, timeoutMs: TASK_TIMEOUT_MS[mode], signal, sandboxed });
              } catch (error) {
                result = { passed: false, seconds: 0, detail: error instanceof Error ? error.message : String(error), status: "error" };
              }
              // A cancelled task is kept as an error row, so it is not scored and a later job runs it again.
              const cancelled = signal.aborted;
              this.deps.store.saveModelBench({
                digest: model.digest,
                model: model.name,
                mode,
                taskId: task.id,
                category: task.category,
                run,
                passed: cancelled ? false : result.passed,
                seconds: result.seconds,
                tokensPerSec: result.tokensPerSec,
                detail: clampText(cancelled ? "Cancelled." : result.detail, 600),
                at: now(),
                status: cancelled || result.status === "error" ? "error" : "ok",
              });
              if (cancelled) break;
              this.job = { ...this.job, completed: this.job.completed + 1 };
            }
          }
        } finally {
          await unloadModel(this.ollamaUrl(), model.name);
        }
      }
      this.job = {
        ...this.job,
        status: signal.aborted ? "cancelled" : "done",
        current: undefined,
        message: signal.aborted ? "Stopped. Finished results are kept." : undefined,
        finishedAt: now(),
      };
    } catch (error) {
      this.job = { ...this.job, status: "failed", current: undefined, message: error instanceof Error ? error.message : String(error), finishedAt: now() };
    } finally {
      this.controller = null;
      this.running = null;
    }
  }
}

/**
 * Removes benchmark folders left behind by a crash or a kill. Runs at daemon start. Only folders untouched for an
 * hour go, so nothing a live job is using is removed. Symlinks are never followed.
 */
export async function sweepBenchTempDirs(options: { root?: string; now?: number; maxAgeMs?: number } = {}): Promise<number> {
  const root = options.root ?? tmpdir();
  const now = options.now ?? Date.now();
  const maxAge = options.maxAgeMs ?? BENCH_TEMP_MAX_AGE_MS;
  let removed = 0;
  let names: string[] = [];
  try {
    names = await readdir(root);
  } catch {
    return 0;
  }
  for (const name of names) {
    if (!name.startsWith(BENCH_TEMP_PREFIX)) continue;
    const path = join(root, name);
    const info = await lstat(path).catch(() => null);
    if (!info || !info.isDirectory() || now - info.mtimeMs < maxAge) continue;
    await rm(path, { recursive: true, force: true });
    removed += 1;
  }
  return removed;
}

function tokensPerSecond(tokensOut: number, durationMs: number): number | undefined {
  return durationMs > 0 && tokensOut > 0 ? Math.round((tokensOut / (durationMs / 1000)) * 10) / 10 : undefined;
}

async function writeFiles(root: string, files: Record<string, string>): Promise<void> {
  for (const [name, content] of Object.entries(files)) {
    await mkdir(dirname(join(root, name)), { recursive: true });
    await writeFile(join(root, name), content, "utf8");
  }
}

/**
 * The real executor: a temp data folder, a temp workspace, and a throwaway FaradayService that auto-approves
 * inside itself only. The daemon's own data, files and sessions are never touched.
 */
export function createServiceExecutor(hostConfig: () => Pick<FarConfig, "models" | "search" | "privacy">): TaskExecutor {
  return async (task, ctx) => {
    if (!ctx.sandboxed) throw new Error(SANDBOX_REFUSAL);
    const host = hostConfig();
    const { FaradayService } = await import("../service.ts");
    const root = await mkdtemp(join(tmpdir(), BENCH_TEMP_PREFIX));
    const workspaceDir = join(root, "workspace");
    const started = Date.now();
    await mkdir(workspaceDir, { recursive: true });
    const svc = new FaradayService({ dataDir: join(root, "data"), seedSample: false, startScheduler: false });
    try {
      await writeFiles(workspaceDir, task.files);
      svc.config.updateModels({ ...host.models, localModel: ctx.model, localTimeoutMs: ctx.timeoutMs, fastEngine: { ...host.models.fastEngine, enabled: false } });
      svc.config.updateSearch(host.search);
      svc.config.updatePrivacy(host.privacy);
      svc.gateway.invalidateLocalProbe();
      // Give the harness a little more than the task cap, so the runner's own timer decides and cancels the run.
      svc.config.updateHarness({ turnTimeoutMs: ctx.timeoutMs + 30_000 });
      await svc.init();
      const workspace = svc.sessions.addWorkspace({ path: workspaceDir, name: "Benchmark copy" });
      const session = svc.sessions.createSession(workspace.id);
      const handle = svc.runControl.startTurn(session.id, { text: task.prompt, mode: "build", access: "auto", route: "private" }, { approve: async () => "once" });
      const runPromise = svc.runControl.waitForRun(handle.runId);
      const onAbort = (): void => svc.runControl.cancelRun(handle.runId);
      ctx.signal.addEventListener("abort", onAbort, { once: true });
      let timer: NodeJS.Timeout | undefined;
      const timedOut = await Promise.race([
        runPromise.then(() => false),
        new Promise<boolean>((resolvePromise) => {
          timer = setTimeout(() => {
            svc.runControl.cancelRun(handle.runId);
            resolvePromise(true);
          }, ctx.timeoutMs);
        }),
      ]);
      if (timer) clearTimeout(timer);
      ctx.signal.removeEventListener("abort", onAbort);
      const result = await runPromise;
      const seconds = Math.round((Date.now() - started) / 100) / 10;
      if (ctx.signal.aborted) return { passed: false, seconds, detail: "Cancelled.", status: "error" };
      const ranOn = svc.store.getRun(handle.runId)?.model;
      const sameModel = typeof ranOn === "string" && ranOn.replace(/:latest$/, "") === ctx.model.replace(/:latest$/, "");
      if (!sameModel) {
        return { passed: false, seconds, detail: `The run used ${ranOn ?? "no model"} instead of ${ctx.model}, so it was not scored.`, status: "error" };
      }
      const modelCalls = svc.store.listMetrics(4000).filter((m) => m.kind === "model_call" && m.meta?.runId === handle.runId);
      const tokensOut = modelCalls.reduce((sum, m) => sum + m.tokensOut, 0);
      const durationMs = modelCalls.reduce((sum, m) => sum + m.durationMs, 0);
      await writeFile(join(workspaceDir, "__reply.txt"), result.text ?? "", "utf8");
      await writeFile(join(workspaceDir, "__check.mjs"), task.check, "utf8");
      const command = "node __check.mjs";
      const check = await runSandboxedCommand({ workspaceRoot: workspaceDir, command, timeoutMs: CHECK_TIMEOUT_MS, modelWrote: true });
      const passed = !timedOut && !result.error && check.exitCode === 0;
      const detail = timedOut
        ? `Timed out after ${ctx.timeoutMs} ms.`
        : result.error
          ? result.error
          : check.exitCode === 0
            ? "Check passed."
            : clampText((check.stderr || check.stdout || `exit ${check.exitCode}`).trim(), 300);
      return { passed, seconds, tokensPerSec: tokensPerSecond(tokensOut, durationMs), detail };
    } finally {
      svc.close();
      await rm(root, { recursive: true, force: true });
    }
  };
}
