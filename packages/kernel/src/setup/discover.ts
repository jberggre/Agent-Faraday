// Finds Hugging Face GGUF models from known makers that the machine should run, and pulls one through Ollama.
// Nothing here runs unless the owner asks: no background search, no automatic download.

import type { SetupCandidate, SetupMachine, SetupPullState } from "@faraday/protocol";
import { estimateFit } from "./models.ts";
import { STARTER_FAMILIES, familyOf } from "./starters.ts";

export const HF_BASE = "https://huggingface.co";
const MIB = 1024 * 1024;
/** Free space kept after a download, on top of the model size. */
export const DOWNLOAD_RESERVE_MB = 10 * 1024;
const REPO_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/;
const QUANT_RE = /^(Q[0-9](_[A-Z0-9]+)*|IQ[0-9]_[A-Z0-9]+)$/;
/** Preferred quants, best first. Q4_K_M is the usual balance of size and quality. */
const QUANT_PREFERENCE = ["Q4_K_M", "Q4_K_S", "Q4_0", "Q5_K_M", "Q3_K_M"];

export function validateRepo(repo: string): string {
  if (!REPO_RE.test(repo)) throw new Error("Repository must look like owner/name, with letters, digits, dots, dashes or underscores.");
  return repo;
}

export function validateQuant(quant: string): string {
  if (!QUANT_RE.test(quant)) throw new Error("Quantization must look like Q4_K_M.");
  return quant;
}

export interface TreeFile {
  path: string;
  size?: number;
  type?: string;
}

/** Draft helpers and vision add-ons carry quant names too, but are not the model and do not run alone. */
const ADD_ON_RE = /(^|[/._-])(mmproj|dflash|draft)($|[/._-])|(^|\/)mtp[/_-]/i;
/** Model tasks that can hold a conversation. Image, speech and other generators are left out. */
const CHAT_TASKS = new Set(["text-generation", "image-text-to-text"]);
const UNCENSORED_RE = /uncensored|abliterat|heretic/i;
/** No preferred quant is smaller than this. A file far below it cannot be the whole model. */
const MIN_BITS_PER_PARAMETER = 2.5;

interface ListedRepo {
  id: string;
  pipeline_tag?: string;
  tags?: string[];
}

/** True for a chat model that is not labelled uncensored. A repo with no task listed must be tagged conversational. */
function suitableRepo(repo: ListedRepo): boolean {
  if ([repo.id, ...(repo.tags ?? [])].some((label) => UNCENSORED_RE.test(label))) return false;
  const talks = (repo.tags ?? []).includes("conversational");
  // Some makers list a chat model that also takes images and sound as "any-to-any".
  if (repo.pipeline_tag === "any-to-any") return talks;
  return repo.pipeline_tag ? CHAT_TASKS.has(repo.pipeline_tag) : talks;
}

/** Billions of parameters as the name states them ("30B"), or 0 when it does not. */
function namedBillions(name: string): number {
  return Math.max(0, ...[...name.matchAll(/(?<=^|[/_.x-])(\d+(?:\.\d+)?)b(?=$|[/_.-])/gi)].map((match) => Number(match[1])));
}

/** Picks the preferred quant from a repo tree. Split GGUF parts are skipped because Ollama cannot load them alone. */
export function pickQuantFile(files: TreeFile[], preferred: string[] = QUANT_PREFERENCE): { quant: string; sizeBytes: number } | null {
  const ggufs = files.filter((f) => f.type !== "directory" && /\.gguf$/i.test(f.path) && !ADD_ON_RE.test(f.path) && !/-\d{5}-of-\d{5}\.gguf$/i.test(f.path) && typeof f.size === "number");
  for (const quant of preferred) {
    const pattern = new RegExp(`(^|[._-])${quant}($|[._-])`, "i");
    const hit = ggufs.find((f) => pattern.test(basenameOf(f.path)));
    if (hit && hit.size) return { quant, sizeBytes: hit.size };
  }
  return null;
}

function basenameOf(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

export interface DiscoverOptions {
  machine: SetupMachine;
  hfBase?: string;
  /** Names of installed models, so they are not offered again. */
  installed?: string[];
  /** Repos asked for from each publisher. */
  limit?: number;
  timeoutMs?: number;
}

async function getJson<T>(url: string, timeoutMs: number): Promise<T> {
  const res = await fetch(url, { headers: { accept: "application/json" }, signal: AbortSignal.timeout(timeoutMs) });
  if (!res.ok) throw new Error(`Hugging Face returned HTTP ${res.status} for ${url}`);
  return (await res.json()) as T;
}

/** Organizations that make models, by their Hugging Face name. */
const MAKERS: Record<string, string> = {
  Qwen: "Qwen (Alibaba)",
  google: "Google",
  openai: "OpenAI",
  mistralai: "Mistral AI",
  "ibm-granite": "IBM",
  nvidia: "NVIDIA",
  microsoft: "Microsoft",
  "meta-llama": "Meta",
  "deepseek-ai": "DeepSeek",
  allenai: "Ai2",
};
/** Well-known groups that convert other people's models to GGUF. Only their copies of a known maker's model count. */
const PACKAGERS = ["ggml-org", "unsloth", "lmstudio-community", "bartowski"];
const SEARCHED = ["Qwen", "google", "mistralai", "ibm-granite", "nvidia", "microsoft", ...PACKAGERS];
const MAX_TREES = 24;
const MAX_RESULTS = 6;

interface Known {
  repo: ListedRepo;
  publisher: string;
  packager?: string;
  license?: string;
}

/** The maker of a listed repo, or null when it is not one Faraday knows. */
function knownMaker(repo: ListedRepo): Known | null {
  const author = repo.id.slice(0, repo.id.indexOf("/"));
  const license = repo.tags?.find((t) => t.startsWith("license:"))?.slice("license:".length);
  if (!PACKAGERS.includes(author)) return MAKERS[author] ? { repo, publisher: MAKERS[author], license } : null;
  // "base_model:owner/name" and "base_model:quantized:owner/name". Every one named must be from a known maker.
  const bases = (repo.tags ?? []).filter((t) => t.startsWith("base_model:")).map((t) => t.slice(t.lastIndexOf(":") + 1));
  const makers = bases.map((base) => MAKERS[base.slice(0, base.indexOf("/"))]);
  if (!makers.length || makers.some((m) => !m)) return null;
  return { repo, publisher: makers[0]!, packager: author, license };
}

export interface DiscoverResult {
  candidates: SetupCandidate[];
  /** true when some of the searches did not answer, so the list may be short. */
  partial: boolean;
}

/**
 * Asks Hugging Face for the chat models of known makers and keeps those that should fit on the graphics card, or in
 * memory without one. A download count says little about quality, so strangers' models are left out altogether.
 */
export async function discoverCandidates(options: DiscoverOptions): Promise<DiscoverResult> {
  const base = (options.hfBase ?? HF_BASE).replace(/\/$/, "");
  const limit = Math.max(1, Math.min(options.limit ?? 10, 30));
  const timeoutMs = options.timeoutMs ?? 10_000;
  const listings = await Promise.allSettled(
    SEARCHED.map((author) => getJson<Array<Partial<ListedRepo>>>(`${base}/api/models?author=${author}&filter=gguf&sort=trendingScore&limit=${limit}`, timeoutMs)),
  );
  const answered = listings.flatMap((l, i) => (l.status === "fulfilled" && Array.isArray(l.value) ? [{ author: SEARCHED[i]!, list: l.value }] : []));
  if (!answered.length) throw (listings[0] as PromiseRejectedResult).reason;

  const installed = new Set((options.installed ?? []).map((name) => name.toLowerCase().replace(/^hf\.co\//, "").split(":")[0]));
  const seen = new Set(STARTER_FAMILIES);
  const perAuthor = answered.map(({ author, list }) =>
    list
      .filter((r): r is ListedRepo => typeof r.id === "string" && REPO_RE.test(r.id) && r.id.startsWith(`${author}/`) && suitableRepo(r as ListedRepo))
      .flatMap((r) => knownMaker(r) ?? []),
  );
  // One from each in turn, so no single publisher fills the list.
  const known: Known[] = [];
  for (let row = 0; row < limit; row++) {
    for (const list of perAuthor) {
      const item = list[row];
      if (!item || installed.has(item.repo.id.toLowerCase()) || seen.has(familyOf(item.repo.id))) continue;
      seen.add(familyOf(item.repo.id));
      known.push(item);
    }
  }

  const results: SetupCandidate[] = [];
  const trees = known.slice(0, MAX_TREES);
  let partial = answered.length < SEARCHED.length;
  for (let i = 0; i < trees.length && results.length < MAX_RESULTS; i += 4) {
    const found = await Promise.all(
      trees.slice(i, i + 4).map(async ({ repo, publisher, packager, license }): Promise<SetupCandidate | null> => {
        try {
          const tree = await getJson<TreeFile[]>(`${base}/api/models/${repo.id}/tree/main`, timeoutMs);
          const pick = pickQuantFile(Array.isArray(tree) ? tree : []);
          if (!pick || pick.sizeBytes * 8 < namedBillions(repo.id) * 1e9 * MIN_BITS_PER_PARAMETER) return null;
          const sizeMb = Math.round(pick.sizeBytes / MIB);
          const est = estimateFit(sizeMb, options.machine);
          if (est.fit !== "should_run") return null;
          const images = repo.pipeline_tag === "image-text-to-text" || repo.pipeline_tag === "any-to-any";
          return { repo: repo.id, quant: pick.quant, sizeMb, publisher, packager, license, images, fit: "should_run", detail: est.detail };
        } catch {
          partial = true;
          return null;
        }
      }),
    );
    for (const candidate of found) if (candidate) results.push(candidate);
  }
  return { candidates: results.slice(0, MAX_RESULTS), partial };
}

/** Size in MB of the file for one repo and quant, read from the repo tree. null when the repo has no such file. */
export async function findQuantSizeMb(repo: string, quant: string, hfBase: string = HF_BASE, timeoutMs = 10_000): Promise<number | null> {
  validateRepo(repo);
  validateQuant(quant);
  const tree = await getJson<TreeFile[]>(`${hfBase.replace(/\/$/, "")}/api/models/${repo}/tree/main`, timeoutMs);
  const pick = pickQuantFile(Array.isArray(tree) ? tree : [], [quant]);
  return pick ? Math.round(pick.sizeBytes / MIB) : null;
}

export function ollamaModelName(repo: string, quant: string): string {
  return `hf.co/${validateRepo(repo)}:${validateQuant(quant)}`;
}

/** Refuses a download unless the disk keeps DOWNLOAD_RESERVE_MB free after the model is written. */
export function checkDiskForPull(sizeMb: number, freeDiskMb: number): void {
  const needed = sizeMb + DOWNLOAD_RESERVE_MB;
  if (freeDiskMb < needed) {
    throw new Error(`Not enough free disk: the model needs about ${sizeMb} MB plus ${DOWNLOAD_RESERVE_MB} MB spare, and ${freeDiskMb} MB is free.`);
  }
}

const failedLine = (detail: string): string => `The download failed. Check your internet connection and try again. Details: ${detail}`;

/**
 * Runs one Ollama pull at a time. start() returns at once; the UI polls state().
 * cancel() aborts the stream. Progress comes from Ollama's NDJSON status lines.
 */
export class PullManager {
  private current: SetupPullState = { status: "idle" };
  private controller: AbortController | null = null;
  private succeeded = false;
  private readonly ollamaUrl: () => string;

  private readonly onDone?: (model: string) => Promise<string>;

  /** `onDone` runs after a finished download and returns the line to show. */
  constructor(ollamaUrl: string | (() => string), onDone?: (model: string) => Promise<string>) {
    this.onDone = onDone;
    this.ollamaUrl = typeof ollamaUrl === "string" ? () => ollamaUrl : ollamaUrl;
  }

  state(): SetupPullState {
    return { ...this.current };
  }

  start(input: { repo: string; quant: string; sizeMb: number; freeDiskMb: number; now?: number }): SetupPullState {
    const repo = validateRepo(input.repo);
    const quant = validateQuant(input.quant);
    return this.startNamed({ ...input, repo, quant, model: ollamaModelName(repo, quant) });
  }

  /** `model` must come from a checked name: it goes to Ollama as it is. */
  startNamed(input: { model: string; repo?: string; quant?: string; sizeMb: number; freeDiskMb: number; now?: number }): SetupPullState {
    if (this.current.status === "running") throw new Error("A download is already running.");
    checkDiskForPull(input.sizeMb, input.freeDiskMb);
    const { repo, quant, model } = input;
    const controller = new AbortController();
    this.controller = controller;
    this.current = { status: "running", repo, quant, model, completedMb: 0, totalMb: input.sizeMb, message: "Starting download", startedAt: input.now ?? Date.now() };
    this.succeeded = false;
    void this.run(model, controller.signal);
    return this.state();
  }

  cancel(): SetupPullState {
    if (this.current.status === "running") this.controller?.abort();
    return this.state();
  }

  /** Stops the stream without changing the recorded outcome. Used on daemon shutdown. */
  close(): void {
    this.controller?.abort();
    this.controller = null;
  }

  private async run(model: string, signal: AbortSignal): Promise<void> {
    try {
      const res = await fetch(`${this.ollamaUrl().replace(/\/$/, "")}/api/pull`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ model, stream: true }),
        signal,
      });
      if (!res.ok || !res.body) throw new Error(`Ollama returned HTTP ${res.status} for the download.`);
      const decoder = new TextDecoder();
      let buffer = "";
      for await (const chunk of res.body) {
        buffer += decoder.decode(chunk as Uint8Array, { stream: true });
        let newline = buffer.indexOf("\n");
        while (newline >= 0) {
          const line = buffer.slice(0, newline).trim();
          buffer = buffer.slice(newline + 1);
          if (line) this.applyLine(line);
          newline = buffer.indexOf("\n");
        }
      }
      if (buffer.trim()) this.applyLine(buffer.trim());
      if (this.succeeded) {
        const said = await this.onDone?.(model).catch((error: unknown) => `Downloaded, but Faraday could not switch to it: ${error instanceof Error ? error.message : String(error)}`);
        this.current = { ...this.current, status: "done", message: said ?? "Downloaded. Load and test it to confirm it works.", finishedAt: Date.now() };
      } else if (this.current.status === "running") {
        this.current = { ...this.current, status: "failed", message: "The download stopped before Ollama confirmed it.", finishedAt: Date.now() };
      }
    } catch (error) {
      if (signal.aborted) {
        // Ollama keeps partial layers until they are removed, so the user is told how to clear them.
        const partial = `Partial data may remain. Ollama clears it with \`ollama rm ${model}\`.`;
        this.current = { ...this.current, status: "cancelled", message: `Download cancelled. ${partial}`, finishedAt: Date.now() };
      } else {
        this.current = { ...this.current, status: "failed", message: failedLine(error instanceof Error ? error.message : String(error)), finishedAt: Date.now() };
      }
    } finally {
      this.controller = null;
    }
  }

  private applyLine(line: string): void {
    let event: { status?: string; total?: number; completed?: number; error?: string };
    try {
      event = JSON.parse(line) as typeof event;
    } catch {
      return;
    }
    if (event.error) {
      this.current = { ...this.current, status: "failed", message: failedLine(event.error), finishedAt: Date.now() };
      return;
    }
    const patch: Partial<SetupPullState> = {};
    if (event.status === "success") {
      this.succeeded = true;
      return;
    }
    if (typeof event.status === "string") patch.message = event.status;
    if (typeof event.total === "number" && event.total > 0) patch.totalMb = Math.round(event.total / MIB);
    if (typeof event.completed === "number") patch.completedMb = Math.round(event.completed / MIB);
    this.current = { ...this.current, ...patch };
  }
}
