// look_at_image: a read-only tool that asks a small vision model one question about one
// workspace image. The planner stays text-only; this tool is the only path to the vision model.

import { withOllama } from "./fastEngine.ts";
import { realpathSync, statSync } from "node:fs";
import { open, readFile } from "node:fs/promises";
import { extname, isAbsolute, relative, resolve, sep } from "node:path";
import { isSignInPath } from "@faraday/sys";
import { isProtectedRead } from "./policy.ts";

export const IMAGE_MODEL = "gemma4:12b";
export const OLLAMA_URL = "http://127.0.0.1:11434";
export const IMAGE_MAX_BYTES = 10 * 1024 * 1024;
export const VERDICT_MAX_CHARS = 600;
export const QUESTION_MAX_CHARS = 1000;
// Both models must fit in this much GPU memory for the planner to stay loaded during a check.
export const VRAM_BUDGET_BYTES = 16 * 1024 ** 3;
const CALL_TIMEOUT_MS = 120_000;
const SWAP_TIMEOUT_MS = 60_000;

export interface VisionImage {
  base64: string;
  mime: string;
}

export interface VisionClient {
  describe(image: VisionImage, question: string): Promise<string>;
}

// Measures and manages the planner model. fits() says whether the planner and the vision model can
// stay loaded together. unloadMain() frees the planner and returns its names; reloadMain() loads them again.
export interface ModelSwap {
  fits(imageBytes: number): Promise<boolean>;
  unloadMain(): Promise<string[]>;
  reloadMain(names: string[]): Promise<void>;
}

export interface LookDeps {
  client: VisionClient;
  swap: ModelSwap;
  now?: () => number;
}

export interface LookTimings {
  swapped: boolean;
  swapOutMs: number;
  callMs: number;
  swapInMs: number;
}

export interface LookResult {
  verdict: string;
  timings: LookTimings;
}

const IMAGE_TYPES: Record<string, { mime: string; magic: (head: Buffer) => boolean }> = {
  ".png": { mime: "image/png", magic: (h) => h.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) },
  ".jpg": { mime: "image/jpeg", magic: (h) => h[0] === 0xff && h[1] === 0xd8 && h[2] === 0xff },
  ".jpeg": { mime: "image/jpeg", magic: (h) => h[0] === 0xff && h[1] === 0xd8 && h[2] === 0xff },
  ".webp": { mime: "image/webp", magic: (h) => h.subarray(0, 4).toString("ascii") === "RIFF" && h.subarray(8, 12).toString("ascii") === "WEBP" },
};

function insideRoot(root: string, path: string): boolean {
  const rel = relative(root, path);
  return rel === "" || (rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel));
}

// Resolves a workspace-relative path to a real file inside the workspace (symlinks included).
export function resolveImagePath(workspaceRoot: string, rel: string): string {
  if (rel.startsWith("/") || rel.startsWith("~") || isAbsolute(rel)) throw new Error("Use a path relative to the workspace.");
  const root = resolve(workspaceRoot);
  if (!insideRoot(root, resolve(root, rel))) throw new Error(`Path is outside the workspace: ${rel}`);
  let real: string;
  try {
    real = realpathSync(resolve(root, rel));
  } catch {
    throw new Error(`No file at ${rel}.`);
  }
  if (!insideRoot(realpathSync(root), real)) throw new Error(`Path is outside the workspace: ${rel}`);
  return real;
}

function capVerdict(text: string): string {
  const trimmed = text.trim();
  if (trimmed === "") return "The model gave no answer.";
  if (trimmed.length <= VERDICT_MAX_CHARS) return trimmed;
  return `${trimmed.slice(0, VERDICT_MAX_CHARS - 1).trimEnd()}…`;
}

// Refuses bad input before any model is touched, then asks the question once.
export async function lookAtImage(args: { path: string; question: string }, workspaceRoot: string, deps: LookDeps): Promise<LookResult> {
  const rel = args.path;
  const question = args.question.trim();
  if (question === "") throw new Error("A question is required.");
  if (question.length > QUESTION_MAX_CHARS) throw new Error(`The question is longer than ${QUESTION_MAX_CHARS} characters.`);
  if (isProtectedRead(rel)) throw new Error(`Protected path: ${rel}`);

  const type = IMAGE_TYPES[extname(rel).toLowerCase()];
  if (!type) throw new Error("look_at_image reads only png, jpg or webp images.");

  const full = resolveImagePath(workspaceRoot, rel);
  if (isSignInPath(full)) throw new Error(`Protected path: ${rel}`);
  const stat = statSync(full);
  if (!stat.isFile()) throw new Error(`${rel} is not a file.`);
  if (stat.size > IMAGE_MAX_BYTES) throw new Error(`${rel} is larger than 10 MB and cannot be checked.`);

  const handle = await open(full, "r");
  const head = Buffer.alloc(12);
  try {
    await handle.read(head, 0, 12, 0);
  } finally {
    await handle.close();
  }
  if (!type.magic(head)) throw new Error(`${rel} is not a png, jpg or webp image.`);

  const bytes = await readFile(full);
  const image: VisionImage = { base64: bytes.toString("base64"), mime: type.mime };
  const now = deps.now ?? Date.now;

  const timings: LookTimings = { swapped: false, swapOutMs: 0, callMs: 0, swapInMs: 0 };
  const needSwap = !(await deps.swap.fits(bytes.length));
  let resident: string[] = [];
  if (needSwap) {
    const started = now();
    resident = await deps.swap.unloadMain();
    timings.swapOutMs = now() - started;
    timings.swapped = true;
  }
  try {
    const started = now();
    const answer = await deps.client.describe(image, question);
    timings.callMs = now() - started;
    return { verdict: capVerdict(answer), timings };
  } finally {
    if (needSwap) {
      const started = now();
      await deps.swap.reloadMain(resident);
      timings.swapInMs = now() - started;
    }
  }
}

function normalizeModelName(name: string): string {
  return name.includes(":") ? name : `${name}:latest`;
}

async function ollamaJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { ...init, signal: AbortSignal.timeout(SWAP_TIMEOUT_MS) });
  if (!res.ok) throw new Error(`Ollama returned HTTP ${res.status} at ${url}`);
  return (await res.json()) as T;
}

interface OllamaPs {
  models?: Array<{ name: string; size?: number; size_vram?: number }>;
}

interface OllamaTags {
  models?: Array<{ name: string; size?: number }>;
}

// Calls Ollama's chat endpoint with the image as base64, in the same style as OllamaAdapter.
export function createOllamaVisionClient(baseUrl = OLLAMA_URL, model = IMAGE_MODEL): VisionClient {
  return {
    async describe(image, question) {
      let res: Response;
      try {
        res = await fetch(`${baseUrl}/api/chat`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            model,
            stream: false,
            think: false,
            messages: [
              {
                role: "user",
                content: `${question}\n\nAnswer in at most three short sentences. If you cannot tell, say so.`,
                images: [image.base64],
              },
            ],
            options: { temperature: 0.1, num_predict: 200 },
          }),
          signal: AbortSignal.timeout(CALL_TIMEOUT_MS),
        });
      } catch (error) {
        throw new Error(`Ollama did not answer at ${baseUrl}: ${error instanceof Error ? error.message : String(error)}`);
      }
      if (!res.ok) {
        const text = await res.text().catch(() => "");
        if (res.status === 404 || /not found/i.test(text)) {
          throw new Error(`${model} is not installed in Ollama. Faraday does not download models.`);
        }
        throw new Error(`Ollama returned HTTP ${res.status}: ${text.slice(0, 200)}`);
      }
      const data = (await res.json()) as { message?: { content?: string }; error?: string };
      if (data.error) throw new Error(`Ollama error: ${data.error}`);
      return data.message?.content ?? "";
    },
  };
}

// Frees the planner only when the planner and the vision model would not fit together.
// Fit is estimated from what Ollama reports as resident plus the vision model's size on disk.
export function createOllamaSwap(baseUrl = OLLAMA_URL, model = IMAGE_MODEL, budgetBytes = VRAM_BUDGET_BYTES): ModelSwap {
  const visionName = normalizeModelName(model);
  const others = async (): Promise<Array<{ name: string; size: number }>> => {
    const ps = await ollamaJson<OllamaPs>(`${baseUrl}/api/ps`);
    return (ps.models ?? [])
      .filter((m) => normalizeModelName(m.name) !== visionName)
      .map((m) => ({ name: m.name, size: m.size_vram ?? m.size ?? 0 }));
  };
  return {
    async fits(imageBytes) {
      const resident = await others();
      if (resident.length === 0) return true;
      const tags = await ollamaJson<OllamaTags>(`${baseUrl}/api/tags`);
      const visionSize = tags.models?.find((m) => normalizeModelName(m.name) === visionName)?.size ?? 0;
      const residentBytes = resident.reduce((sum, m) => sum + m.size, 0);
      return residentBytes + visionSize + imageBytes <= budgetBytes;
    },
    async unloadMain() {
      const resident = await others();
      for (const m of resident) {
        await ollamaJson(`${baseUrl}/api/generate`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ model: m.name, keep_alive: 0 }),
        });
      }
      return resident.map((m) => m.name);
    },
    async reloadMain(names) {
      for (const name of names) {
        await ollamaJson(`${baseUrl}/api/generate`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ model: name, prompt: "", stream: false }),
        });
      }
    },
  };
}

export function defaultVisionDeps(): LookDeps {
  return { client: createOllamaVisionClient(), swap: createOllamaSwap() };
}

/** Looks with the vision model in Ollama, with the faster engine off the card meanwhile. */
export function lookWithOllama(input: Parameters<typeof lookAtImage>[0], root: string, signal?: AbortSignal): ReturnType<typeof lookAtImage> {
  return withOllama(signal, () => lookAtImage(input, root, defaultVisionDeps()), IMAGE_MODEL);
}
