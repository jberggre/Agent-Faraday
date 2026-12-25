// Lets image renders and local models take turns on one graphics card.
// On whenever a ComfyUI on this computer answers, and does nothing otherwise. config/gpu-turns.json
// changes it, and "enabled": false there switches it off. Read before each local model call, so no restart.

import { execFile } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { nowUnix } from "@faraday/protocol";
import type { ModelAdapter } from "./models.ts";

const MIB = 1024 * 1024;
const PROBE_TIMEOUT_MS = 2500;
/** ComfyUI keeps a few hundred MB for itself even when it has let go of its models. */
const HOLDING_BYTES = 1024 * MIB;
/** Reload a model only when that would move at least this much more of it onto the card. */
const WORTH_RELOADING_MIB = 3072;
/** Left out when working out how much of a model could fit. */
const CARD_RESERVE_MIB = 1536;
/** A model that stays partly on the processor anyway must not be reloaded before every call. */
const RELOAD_AGAIN_MS = 30 * 60_000;
const lastReload = new Map<string, number>();

export interface GpuTurnsConfig {
  enabled: boolean;
  comfyUrl: string;
  /** Lock files of programs that render in several steps. Each holds {"pid": number}. */
  lockFiles: string[];
  maxWaitMinutes: number;
  /** The program that reports card memory. */
  nvidiaSmi: string;
  /** There is no settings file, so this applies only while ComfyUI answers. */
  byDefault?: boolean;
}

export interface GpuTurnTimings {
  pollMs: number;
  /** An empty queue must stay empty this long before Faraday takes the card, so a batch is not interrupted. */
  quietMs: number;
  releaseMs: number;
}

export const GPU_TURN_TIMINGS: Readonly<GpuTurnTimings> = { pollMs: 1000, quietMs: 5000, releaseMs: 60_000 };

/** The address set for pictures, when there is one on this computer, or ComfyUI's usual one. */
function localComfyUrl(configDir: string): string {
  try {
    const url = (JSON.parse(readFileSync(join(configDir, "pictures.json"), "utf8")) as { url?: unknown }).url;
    if (typeof url === "string" && /^http:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?\/?$/.test(url)) return url.replace(/\/$/, "");
  } catch {
    // Not set up.
  }
  return "http://127.0.0.1:8188";
}

export function readGpuTurnsConfig(configDir: string): GpuTurnsConfig | null {
  let raw: Partial<GpuTurnsConfig>;
  try {
    raw = JSON.parse(readFileSync(join(configDir, "gpu-turns.json"), "utf8")) as Partial<GpuTurnsConfig>;
  } catch (error) {
    // No file is the normal case. A file that can't be read or understood leaves it off, as the owner wrote something.
    if ((error as { code?: string }).code !== "ENOENT") return null;
    return { enabled: true, comfyUrl: localComfyUrl(configDir), lockFiles: [], maxWaitMinutes: 45, nvidiaSmi: "nvidia-smi", byDefault: true };
  }
  if (typeof raw !== "object" || raw === null || raw.enabled !== true) return null;
  return {
    enabled: true,
    comfyUrl: (typeof raw.comfyUrl === "string" ? raw.comfyUrl : "http://127.0.0.1:8188").replace(/\/$/, ""),
    lockFiles: Array.isArray(raw.lockFiles) ? raw.lockFiles.filter((file): file is string => typeof file === "string") : [],
    maxWaitMinutes:
      typeof raw.maxWaitMinutes === "number" && Number.isFinite(raw.maxWaitMinutes)
        ? Math.max(1, Math.min(240, raw.maxWaitMinutes))
        : 45,
    nvidiaSmi: typeof raw.nvidiaSmi === "string" ? raw.nvidiaSmi : "nvidia-smi",
  };
}

async function getJson<T>(url: string): Promise<T | null> {
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(PROBE_TIMEOUT_MS) });
    if (!res.ok) {
      await res.body?.cancel().catch(() => undefined);
      return null;
    }
    return (await res.json()) as T;
  } catch {
    return null;
  }
}

function lockIsHeld(file: string): boolean {
  try {
    const pid = Number((JSON.parse(readFileSync(file, "utf8")) as { pid?: unknown }).pid);
    if (!Number.isInteger(pid) || pid <= 0) return false;
    try {
      process.kill(pid, 0);
      return true;
    } catch (error) {
      return (error as { code?: string }).code === "EPERM";
    }
  } catch {
    return false;
  }
}

/** True while a render is running or queued. A renderer that is not answering is not rendering. */
export async function renderActive(config: GpuTurnsConfig): Promise<boolean> {
  if (config.lockFiles.some(lockIsHeld)) return true;
  const queue = await getJson<{ queue_running?: unknown[]; queue_pending?: unknown[] }>(`${config.comfyUrl}/queue`);
  return (queue?.queue_running?.length ?? 0) + (queue?.queue_pending?.length ?? 0) > 0;
}

function nvidiaSmi(config: Pick<GpuTurnsConfig, "nvidiaSmi">, query: string): Promise<string[][] | null> {
  return new Promise((resolvePromise) => {
    execFile(config.nvidiaSmi, [query, "--format=csv,noheader,nounits"], { timeout: PROBE_TIMEOUT_MS }, (error, stdout) =>
      resolvePromise(error ? null : stdout.trim().split("\n").map((line) => line.split(",").map((part) => part.trim()))),
    );
  });
}

/** Free card memory in MiB, or null when the driver can't say. */
export async function freeCardMib(nvidiaSmiPath = process.env.FARADAY_NVIDIA_SMI ?? "nvidia-smi"): Promise<number | null> {
  const free = Number((await nvidiaSmi({ nvidiaSmi: nvidiaSmiPath }, "--query-gpu=memory.free"))?.[0]?.[0] || NaN);
  return Number.isFinite(free) ? free : null;
}

/** Card memory in MiB, from the driver. ComfyUI's and Ollama's own numbers leave memory out. */
async function readCard(config: GpuTurnsConfig): Promise<{ free: number; comfy: number; ollama: number } | null> {
  const [apps, card] = await Promise.all([
    nvidiaSmi(config, "--query-compute-apps=process_name,used_memory"),
    nvidiaSmi(config, "--query-gpu=memory.free"),
  ]);
  const free = Number(card?.[0]?.[0]);
  if (!apps || !Number.isFinite(free)) return null;
  const usedBy = (name: RegExp): number =>
    apps.filter((app) => name.test(app[0] ?? "")).reduce((sum, app) => sum + (Number(app.at(-1)) || 0), 0);
  return { free, comfy: usedBy(/comfyui/i), ollama: usedBy(/ollama/i) };
}

async function comfyHolds(config: GpuTurnsConfig): Promise<boolean> {
  const card = await readCard(config);
  if (card && card.comfy * MIB > HOLDING_BYTES) return true;
  const stats = await getJson<{ devices?: Array<{ torch_vram_total?: number }> }>(`${config.comfyUrl}/system_stats`);
  return (stats?.devices ?? []).some((device) => (device.torch_vram_total ?? 0) > HOLDING_BYTES);
}

type OllamaModels = { models?: Array<{ name?: string; size?: number }> };
const fullName = (model: string): string => (model.includes(":") ? model : `${model}:latest`);

async function modelIsLoaded(baseUrl: string, model: string): Promise<boolean> {
  const ps = await getJson<OllamaModels>(`${baseUrl}/api/ps`);
  return (ps?.models ?? []).some((entry) => entry.name === fullName(model));
}

/** A model that loaded while the card was full stays partly on the processor until it is reloaded. */
async function worthReloading(config: GpuTurnsConfig, baseUrl: string, model: string): Promise<boolean> {
  const name = fullName(model);
  if (Date.now() - (lastReload.get(name) ?? -Infinity) < RELOAD_AGAIN_MS) return false;
  const [card, ps, tags] = await Promise.all([
    readCard(config),
    getJson<OllamaModels>(`${baseUrl}/api/ps`),
    getJson<OllamaModels>(`${baseUrl}/api/tags`),
  ]);
  // With two models loaded the driver's number cannot be split between them.
  if (!card || ps?.models?.length !== 1 || ps.models[0]?.name !== name) return false;
  const weights = (tags?.models?.find((entry) => entry.name === name)?.size ?? 0) / MIB;
  const couldHold = Math.min(weights, card.ollama + card.free + card.comfy - CARD_RESERVE_MIB);
  return couldHold - card.ollama > WORTH_RELOADING_MIB;
}

/** Ollama finishes a reply in progress before it unloads. */
async function unloadModel(baseUrl: string, model: string): Promise<void> {
  lastReload.set(fullName(model), Date.now());
  await fetch(`${baseUrl}/api/generate`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ model, keep_alive: 0 }),
    signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
  })
    .then((res) => res.body?.cancel())
    .catch(() => undefined);
}

function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolvePromise, reject) => {
    const cancelled = (): void => {
      clearTimeout(timer);
      reject(new Error("Run cancelled."));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", cancelled);
      resolvePromise();
    }, ms);
    if (signal?.aborted) cancelled();
    else signal?.addEventListener("abort", cancelled, { once: true });
  });
}

/** A model Faraday is about to load in Ollama outside a run. */
export function ollamaTurn(model: string, baseUrl: string): ModelAdapter {
  return { id: "ollama", kind: "local", model, baseUrl } as unknown as ModelAdapter;
}

export function usesLocalCard(adapter: ModelAdapter): boolean {
  if (adapter.kind === "local") return true;
  // llama.cpp and other local servers are set up as OpenAI-compatible endpoints on this machine.
  const baseUrl = (adapter as { baseUrl?: unknown }).baseUrl;
  return typeof baseUrl === "string" && /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:|\/|$)/i.test(baseUrl);
}

/**
 * Waits until no render needs the card, and gets ComfyUI to release idle memory before a model loads.
 * Returns the milliseconds spent, so the caller can leave them out of its time limit.
 */
export async function waitForGpuTurn(options: {
  configDir: string;
  adapter: ModelAdapter;
  signal?: AbortSignal;
  /** For callers without a signal: checked on every poll. */
  cancelled?: () => boolean;
  onWait?: (text: string) => void;
  timings?: Partial<GpuTurnTimings>;
}): Promise<number> {
  const { adapter, signal } = options;
  if (!usesLocalCard(adapter)) return 0;
  const config = readGpuTurnsConfig(options.configDir);
  if (!config) return 0;
  // Without a ComfyUI, one refused connection is all this costs.
  if (config.byDefault && !(await getJson(`${config.comfyUrl}/queue`))) return 0;
  const timings = { ...GPU_TURN_TIMINGS, ...options.timings };
  const started = Date.now();
  const limitMs = config.maxWaitMinutes * 60_000;
  let told = false;
  const rest = async (ms: number): Promise<void> => {
    await pause(ms, signal);
    if (options.cancelled?.()) throw new Error("Run cancelled.");
  };

  for (;;) {
    while (await renderActive(config)) {
      if (!told) {
        told = true;
        options.onWait?.("Waiting for a render to finish. Faraday continues by itself after it.");
      }
      if (Date.now() - started >= limitMs) {
        throw new Error(
          `A render has used the graphics card for ${config.maxWaitMinutes} minutes, so Faraday stopped waiting. Send "continue" when it is done.`,
        );
      }
      await rest(timings.pollMs);
    }
    const baseUrl = (adapter as { baseUrl?: string }).baseUrl;
    if (adapter.id === "ollama" && baseUrl && (await modelIsLoaded(baseUrl, adapter.model))) {
      if (!(await worthReloading(config, baseUrl, adapter.model))) break;
      await unloadModel(baseUrl, adapter.model);
      const goneBy = Date.now() + timings.releaseMs;
      while (Date.now() < goneBy && (await modelIsLoaded(baseUrl, adapter.model))) await rest(timings.pollMs);
      continue;
    }
    // A model that is on the card already has its room.
    if (await adapter.loaded?.()) break;
    if (!(await comfyHolds(config))) break;

    const quietUntil = Date.now() + timings.quietMs;
    let busyAgain = false;
    while (!busyAgain && Date.now() < quietUntil) {
      await rest(Math.min(timings.pollMs, timings.quietMs));
      busyAgain = await renderActive(config);
    }
    if (busyAgain) continue;

    // Best effort: if ComfyUI does not let go, the model still loads, only slower.
    await fetch(`${config.comfyUrl}/free`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ unload_models: true, free_memory: true }),
      signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
    })
      .then((res) => res.body?.cancel())
      .catch(() => undefined);
    const releaseBy = Date.now() + timings.releaseMs;
    while (Date.now() < releaseBy && (await comfyHolds(config))) await rest(timings.pollMs);
    if (!(await renderActive(config))) break;
  }
  return Date.now() - started;
}

/** The run-aware form: shows the wait in the session and keeps it out of the run's time limit. */
export async function takeGpuTurn(
  ctx: {
    readonly config: { readonly configDir: string };
    readonly ownerWaitMs: Map<string, number>;
    readonly cancelledRuns: Set<string>;
    emitEvent: (sessionId: string, runId: string, type: "note", data: Record<string, unknown>) => unknown;
  },
  run: { sessionId: string; runId: string; adapter: ModelAdapter; signal?: AbortSignal },
): Promise<void> {
  const waited = await waitForGpuTurn({
    configDir: ctx.config.configDir,
    adapter: run.adapter,
    ...(run.signal ? { signal: run.signal } : {}),
    cancelled: () => ctx.cancelledRuns.has(run.runId),
    // "fallback" is the note kind the web app already shows as plain text.
    onWait: (text) => ctx.emitEvent(run.sessionId, run.runId, "note", { kind: "fallback", reason: "gpu-turn", text, at: nowUnix() }),
  });
  if (waited > 0) ctx.ownerWaitMs.set(run.runId, (ctx.ownerWaitMs.get(run.runId) ?? 0) + waited);
}
