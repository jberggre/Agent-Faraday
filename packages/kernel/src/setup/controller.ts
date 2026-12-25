// Wires the setup pieces together for the daemon: machine, installed models, benchmark job, downloads and dismissal.

import type { FarConfig, SetupDiscoverResponse, SetupJobState, SetupPullState, SetupState } from "@faraday/protocol";
import type { Store } from "../store.ts";
import { probeSandbox, sandboxFix } from "@faraday/sys";
import { STARTERS, SUGGESTED, startersFor, suggestionsFor } from "./starters.ts";
import { PullManager, HF_BASE, discoverCandidates, findQuantSizeMb, validateQuant, validateRepo } from "./discover.ts";
import { bestFitFirst, classifyModel, listInstalledModels } from "./models.ts";
import { createMachineProbe } from "./machine.ts";
import { scoreSetup } from "./score.ts";
import { SetupRunner, createServiceExecutor, type BenchMode, type TaskExecutor } from "./runner.ts";

export const DISMISSED_KEY = "setup_dismissed";

export interface SetupControllerDeps {
  store: Store;
  config: () => FarConfig;
  /** Chat runs in progress. A benchmark refuses to start while this is above zero. */
  activeChatRuns: () => number;
  /** Waits for a render before a model is loaded. */
  takeTurn?: (model: string, signal: AbortSignal) => Promise<unknown>;
  executeTask?: TaskExecutor;
  /** Makes a model the one Faraday answers with. */
  useModel?: (name: string) => Promise<void>;
  hfBase?: string;
}

export const BENCH_BUSY_MESSAGE = "A model benchmark is running. Wait for it to finish or cancel it in Settings -> Models.";

export class RequestError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "RequestError";
    this.status = status;
  }
}

/** Ollama lists a model without a tag as NAME:latest. */
const sameModel = (a: string, b: string): boolean => a === b || a === `${b}:latest` || `${a}:latest` === b;

export class SetupController {
  private readonly deps: SetupControllerDeps;
  private readonly machine: ReturnType<typeof createMachineProbe>;
  private readonly runner: SetupRunner;
  private readonly pulls: PullManager;
  private readonly hfBase: string;

  constructor(deps: SetupControllerDeps) {
    this.deps = deps;
    this.hfBase = deps.hfBase ?? HF_BASE;
    this.machine = createMachineProbe();
    const ollamaUrl = (): string => this.deps.config().models.ollamaUrl;
    this.runner = new SetupRunner({
      store: deps.store,
      ollamaUrl,
      activeChatRuns: deps.activeChatRuns,
      takeTurn: deps.takeTurn,
      executeTask: deps.executeTask ?? createServiceExecutor(() => deps.config()),
    });
    this.pulls = new PullManager(ollamaUrl, (model) => this.useIfNeeded(model));
  }

  async state(): Promise<SetupState> {
    const machine = await this.machine();
    let models: SetupState["models"] = [];
    let ollamaError: string | undefined;
    try {
      const installed = await listInstalledModels(this.deps.config().models.ollamaUrl);
      models = bestFitFirst(installed.map((m) => classifyModel(m, machine, this.deps.store.getModelFit(m.digest))));
    } catch (error) {
      ollamaError = error instanceof Error ? error.message : String(error);
    }
    const results = scoreSetup({ installed: models.map((m) => ({ name: m.name, digest: m.digest })), results: this.deps.store.listModelBench() });
    const dismissed = this.deps.store.getMeta(DISMISSED_KEY) === "1";
    const hasChat = this.deps.store.listSessions(200).some((s) => Boolean(s.lastMessage));
    const name = this.deps.config().models.localModel;
    let sandbox = await probeSandbox();
    // Installing it while the page is open should show without a restart.
    if (!sandbox.proven) sandbox = await probeSandbox(true);
    return {
      machine,
      models,
      ollamaError,
      mainModel: { name, installed: models.some((m) => sameModel(m.name, name)) },
      starters: startersFor(machine),
      suggestions: suggestionsFor(machine, models.map((m) => m.name)),
      sandbox: { proven: sandbox.proven, detail: sandbox.detail, fix: sandboxFix(sandbox) },
      job: this.runner.state(),
      pull: this.pulls.state(),
      results,
      firstRun: !dismissed && !hasChat,
      dismissed,
    };
  }

  async startBench(input: { models: string[]; mode: BenchMode | string; fresh?: boolean }): Promise<SetupJobState> {
    if (input.mode !== "quick" && input.mode !== "full") throw new RequestError(400, "Mode must be quick or full.");
    const mode: BenchMode = input.mode;
    if (!Array.isArray(input.models) || input.models.length === 0) throw new RequestError(400, "Choose at least one model.");
    const installed = await this.installed();
    const refs = input.models.map((name) => {
      const model = installed.find((m) => m.name === name);
      if (!model) throw new RequestError(400, `${name} is not installed in Ollama.`);
      return { name: model.name, digest: model.digest };
    });
    try {
      return this.runner.start({ models: refs, mode, fresh: input.fresh === true });
    } catch (error) {
      throw new RequestError(409, error instanceof Error ? error.message : String(error));
    }
  }

  /** True while a benchmark job runs. Chat turns and scheduled jobs are refused then. */
  benchRunning(): boolean {
    return this.runner.isRunning();
  }

  cancelBench(): SetupJobState {
    return this.runner.cancel();
  }

  async discover(): Promise<SetupDiscoverResponse> {
    const machine = await this.machine({ fresh: true });
    try {
      // Without Ollama the search still works; it just cannot leave out what is installed.
      const installed = await this.installed().catch(() => []);
      return { machine, ...(await discoverCandidates({ machine, hfBase: this.hfBase, installed: installed.map((m) => m.name) })) };
    } catch (error) {
      throw new RequestError(502, `Could not reach Hugging Face: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  async startPull(input: { repo: string; quant: string }): Promise<SetupPullState> {
    let repo: string;
    let quant: string;
    try {
      repo = validateRepo(input.repo);
      quant = validateQuant(input.quant);
    } catch (error) {
      throw new RequestError(400, error instanceof Error ? error.message : String(error));
    }
    let sizeMb: number | null;
    try {
      sizeMb = await findQuantSizeMb(repo, quant, this.hfBase);
    } catch (error) {
      throw new RequestError(502, `Could not read the file list from Hugging Face: ${error instanceof Error ? error.message : String(error)}`);
    }
    if (sizeMb === null) throw new RequestError(400, `${repo} has no ${quant} GGUF file.`);
    const machine = await this.machine({ fresh: true });
    try {
      return this.pulls.start({ repo, quant, sizeMb, freeDiskMb: machine.freeDiskMb });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new RequestError(message.includes("already running") ? 409 : 400, message);
    }
  }

  /** Downloads one of the models setup suggests. Only names on that list are accepted. */
  async startStarter(name: string): Promise<SetupPullState> {
    const starter = [...STARTERS, ...SUGGESTED].find((s) => s.name === name);
    if (!starter) throw new RequestError(400, `${name || "That"} is not one of the suggested models.`);
    const machine = await this.machine({ fresh: true });
    try {
      return this.pulls.startNamed({ model: starter.name, sizeMb: starter.sizeMb, freeDiskMb: machine.freeDiskMb });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new RequestError(message.includes("already running") ? 409 : 400, message);
    }
  }

  /** After a download: the new model becomes the main one only when the main one is not there. Says what happened. */
  private async useIfNeeded(model: string): Promise<string> {
    const main = this.deps.config().models.localModel;
    const installed = await this.installed();
    if (!this.deps.useModel || installed.some((m) => sameModel(m.name, main))) return `Downloaded. Faraday still answers with ${main}.`;
    await this.deps.useModel(model);
    return `Downloaded. Faraday now answers with ${model}.`;
  }

  cancelPull(): SetupPullState {
    return this.pulls.cancel();
  }

  dismiss(): { dismissed: true } {
    this.deps.store.setMeta(DISMISSED_KEY, "1");
    return { dismissed: true };
  }

  close(): void {
    this.runner.close();
    this.pulls.close();
  }

  private async installed(): Promise<Array<{ name: string; digest: string }>> {
    try {
      return await listInstalledModels(this.deps.config().models.ollamaUrl);
    } catch (error) {
      throw new RequestError(502, `Ollama did not answer: ${error instanceof Error ? error.message : String(error)}`);
    }
  }
}
