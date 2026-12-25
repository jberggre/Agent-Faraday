// Pictures with ComfyUI on this computer: settings, the ComfyUI client and the workflow builder.
// Only a loopback address is accepted, so prompts and pictures never leave the machine.
// Nothing here installs or downloads anything: models and workflows must already be in ComfyUI.

import { existsSync, mkdirSync, readFileSync, lstatSync, readdirSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { dirname, isAbsolute, join } from "node:path";

export const DEFAULT_COMFY_URL = "http://127.0.0.1:8188";
export const DEFAULT_TIME_LIMIT_MIN = 10;
export const MAX_TIME_LIMIT_MIN = 30;
export const PROMPT_MAX_CHARS = 1000;

export interface PictureSettings {
  enabled: boolean;
  /** Turned on only after the address answered once. */
  confirmed: boolean;
  url: string;
  /** "default" or the name of a workflow file in the workflows folder. */
  workflow: string;
  /** Empty: the first checkpoint ComfyUI lists. */
  checkpoint: string;
  timeLimitMinutes: number;
  /** Extra node types the owner allows in workflow files. Set by the owner: in the Pictures card, after being shown the names, or by hand. */
  allowedNodes?: string[];
}

export const DEFAULT_PICTURE_SETTINGS: PictureSettings = {
  enabled: false,
  confirmed: false,
  url: DEFAULT_COMFY_URL,
  workflow: "default",
  checkpoint: "",
  timeLimitMinutes: DEFAULT_TIME_LIMIT_MIN,
};

export function isLoopbackUrl(url: string): boolean {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (parsed.protocol !== "http:") return false;
  return ["127.0.0.1", "localhost", "[::1]"].includes(parsed.hostname);
}

/** Pictures and their records live next to the config folder, in the data folder. */
export function pictureDirFor(configDir: string): string {
  return join(dirname(configDir), "pictures");
}

function settingsPath(configDir: string): string {
  return join(configDir, "pictures.json");
}

export function readPictureSettings(configDir: string): PictureSettings {
  let raw: Partial<PictureSettings> = {};
  try {
    raw = JSON.parse(readFileSync(settingsPath(configDir), "utf8")) as Partial<PictureSettings>;
  } catch {
    // Missing or unreadable: off, with the defaults.
  }
  const url = typeof raw.url === "string" && isLoopbackUrl(raw.url) ? raw.url.replace(/\/$/, "") : DEFAULT_COMFY_URL;
  const minutes = typeof raw.timeLimitMinutes === "number" && Number.isFinite(raw.timeLimitMinutes) ? raw.timeLimitMinutes : DEFAULT_TIME_LIMIT_MIN;
  return {
    enabled: raw.enabled === true && raw.confirmed === true,
    confirmed: raw.confirmed === true,
    url,
    workflow: typeof raw.workflow === "string" && /^[A-Za-z0-9_.-]{1,80}$/.test(raw.workflow) ? raw.workflow : "default",
    checkpoint: typeof raw.checkpoint === "string" ? raw.checkpoint.slice(0, 200) : "",
    timeLimitMinutes: Math.max(1, Math.min(MAX_TIME_LIMIT_MIN, Math.round(minutes))),
    ...(Array.isArray(raw.allowedNodes) ? { allowedNodes: raw.allowedNodes.filter((n): n is string => typeof n === "string") } : {}),
  };
}

/** Written by a temporary file and a rename, so a crash never leaves half a file. */
export function writePictureSettings(configDir: string, settings: PictureSettings): void {
  mkdirSync(configDir, { recursive: true });
  const path = settingsPath(configDir);
  const temp = `${path}.tmp`;
  writeFileSync(temp, `${JSON.stringify(settings, null, 2)}\n`);
  renameSync(temp, path);
}

export type FetchLike = (url: string, init?: RequestInit) => Promise<Response>;

export interface QueueEntry {
  0: number;
  1: string;
  [key: number]: unknown;
}

export interface QueueState {
  queue_running: QueueEntry[];
  queue_pending: QueueEntry[];
}

export interface HistoryEntry {
  outputs?: Record<string, { images?: Array<{ filename: string; subfolder: string; type: string }> }>;
  status?: { completed?: boolean; status_str?: string; messages?: unknown[] };
}

export interface ComfyClient {
  readonly url: string;
  stats(): Promise<unknown>;
  objectInfo(): Promise<Record<string, unknown>>;
  queue(): Promise<QueueState>;
  history(promptId: string): Promise<HistoryEntry | null>;
  submit(workflow: ApiWorkflow, clientId: string): Promise<string>;
  interrupt(promptId: string): Promise<void>;
  deleteQueued(promptId: string): Promise<void>;
  forget(promptId: string): Promise<void>;
  view(filename: string, subfolder: string, type: string): Promise<Buffer>;
  /** Where ComfyUI on this computer keeps temporary pictures, or null when it does not say. */
  tempDir(): Promise<string | null>;
}

/** ComfyUI's API format: node id to { class_type, inputs }. */
export interface ApiNode {
  class_type: string;
  inputs: Record<string, unknown>;
  _meta?: { title?: string };
}
export type ApiWorkflow = Record<string, ApiNode>;

export function createComfyClient(url: string, fetchImpl: FetchLike = fetch, timeoutMs = 10_000): ComfyClient {
  const base = url.replace(/\/$/, "");
  const call = async (path: string, init?: RequestInit): Promise<Response> => {
    const res = await fetchImpl(`${base}${path}`, { ...init, redirect: "error", signal: AbortSignal.timeout(timeoutMs) });
    if (!res.ok) {
      await res.body?.cancel().catch(() => undefined);
      throw new Error(`ComfyUI answered ${res.status} for ${path}.`);
    }
    return res;
  };
  const json = async <T>(path: string, init?: RequestInit): Promise<T> => (await call(path, init)).json() as Promise<T>;
  const post = (path: string, body: unknown): Promise<Response> =>
    call(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

  return {
    url: base,
    stats: () => json("/system_stats"),
    objectInfo: () => json("/object_info"),
    queue: () => json<QueueState>("/queue"),
    async history(promptId) {
      const found = await json<Record<string, HistoryEntry>>(`/history/${encodeURIComponent(promptId)}`);
      return found[promptId] ?? null;
    },
    async submit(workflow, clientId) {
      const answer = await json<{ prompt_id?: string; node_errors?: Record<string, unknown> }>("/prompt", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ prompt: workflow, client_id: clientId }),
      });
      if (!answer.prompt_id) throw new Error("ComfyUI did not accept the workflow.");
      return answer.prompt_id;
    },
    // ComfyUI 0.49 stops the job only if this one is running. Older ones ignore the id and stop whatever runs,
    // so the caller still checks first.
    async interrupt(promptId) {
      await post("/interrupt", { prompt_id: promptId }).then((res) => res.body?.cancel());
    },
    // Removes one of its own waiting jobs. Other people's jobs are never named here.
    async deleteQueued(promptId) {
      await post("/queue", { delete: [promptId] }).then((res) => res.body?.cancel());
    },
    async forget(promptId) {
      await post("/history", { delete: [promptId] }).then((res) => res.body?.cancel());
    },
    async tempDir() {
      const stats = await json<{ system?: { argv?: unknown } }>("/system_stats");
      const argv = Array.isArray(stats.system?.argv) ? stats.system.argv.map(String) : [];
      const flag = (name: string): string | undefined => {
        const at = argv.findIndex((arg) => arg === name || arg.startsWith(`${name}=`));
        return at < 0 ? undefined : argv[at]!.includes("=") ? argv[at]!.slice(name.length + 1) : argv[at + 1];
      };
      // A relative folder is relative to wherever ComfyUI was started, which only ComfyUI knows.
      const set = flag("--temp-directory") ?? flag("--base-directory");
      if (set) return isAbsolute(set) ? join(set, "temp") : null;
      const folders = await json<{ custom_nodes?: string[] }>("/internal/folder_paths");
      const nodes = folders.custom_nodes?.[0];
      return nodes && isAbsolute(nodes) ? join(dirname(nodes), "temp") : null;
    },
    async view(filename, subfolder, type) {
      const query = new URLSearchParams({ filename, subfolder, type });
      return Buffer.from(await (await call(`/view?${query}`)).arrayBuffer());
    },
  };
}

/** /interrupt takes a prompt_id from ComfyUI 0.3.57. Before that, or if the version is unknown, it stops any job. */
export function canAimInterrupt(stats: unknown): boolean {
  const version = (stats as { system?: { comfyui_version?: unknown } } | null)?.system?.comfyui_version;
  const match = typeof version === "string" ? /^v?(\d+)\.(\d+)\.(\d+)/.exec(version) : null;
  if (!match) return false;
  const [major = 0, minor = 0, patch = 0] = match.slice(1).map(Number);
  return major > 0 || minor > 3 || (minor === 3 && patch >= 57);
}

export function listCheckpoints(objectInfo: Record<string, unknown>): string[] {
  const loader = objectInfo.CheckpointLoaderSimple as { input?: { required?: Record<string, unknown[]> } } | undefined;
  const choices = loader?.input?.required?.ckpt_name?.[0];
  return Array.isArray(choices) ? choices.filter((name): name is string => typeof name === "string") : [];
}

/** The sampler and scheduler are picked from what this ComfyUI lists, never assumed. */
function pickChoice(objectInfo: Record<string, unknown>, node: string, input: string, preferred: string[]): string | null {
  const spec = (objectInfo[node] as { input?: { required?: Record<string, unknown[]> } } | undefined)?.input?.required?.[input];
  const choices = Array.isArray(spec?.[0]) ? (spec[0] as unknown[]).filter((v): v is string => typeof v === "string") : [];
  return preferred.find((name) => choices.includes(name)) ?? choices[0] ?? null;
}

export interface DefaultWorkflowInput {
  objectInfo: Record<string, unknown>;
  checkpoint: string;
  prompt: string;
  width?: number;
  height?: number;
  steps?: number;
  seed?: number;
}

/** A plain text-to-image graph built from nodes every ComfyUI has. Returns null when a needed node is missing. */
export function defaultWorkflow(input: DefaultWorkflowInput): ApiWorkflow | null {
  const needed = ["CheckpointLoaderSimple", "CLIPTextEncode", "EmptyLatentImage", "KSampler", "VAEDecode", "SaveImage"];
  if (!needed.every((node) => node in input.objectInfo)) return null;
  const sampler = pickChoice(input.objectInfo, "KSampler", "sampler_name", ["euler", "dpmpp_2m"]);
  const scheduler = pickChoice(input.objectInfo, "KSampler", "scheduler", ["normal", "karras"]);
  return {
    "1": { class_type: "CheckpointLoaderSimple", inputs: { ckpt_name: input.checkpoint } },
    "2": { class_type: "CLIPTextEncode", inputs: { text: input.prompt, clip: ["1", 1] }, _meta: { title: "Prompt" } },
    "3": { class_type: "CLIPTextEncode", inputs: { text: "", clip: ["1", 1] } },
    "4": { class_type: "EmptyLatentImage", inputs: { width: input.width ?? 768, height: input.height ?? 768, batch_size: 1 } },
    "5": {
      class_type: "KSampler",
      inputs: {
        seed: input.seed ?? Math.floor(Math.random() * 2 ** 31),
        steps: input.steps ?? 20,
        cfg: 7,
        sampler_name: sampler,
        scheduler,
        denoise: 1,
        model: ["1", 0],
        positive: ["2", 0],
        negative: ["3", 0],
        latent_image: ["4", 0],
      },
    },
    "6": { class_type: "VAEDecode", inputs: { samples: ["5", 0], vae: ["1", 2] } },
    "7": { class_type: "SaveImage", inputs: { filename_prefix: "faraday", images: ["6", 0] } },
  };
}

/** ComfyUI's own nodes that only make a picture from models it already has. Custom nodes can read, write or
 *  fetch anything, so a workflow with any other node is refused unless the owner lists it in allowedNodes. */
export const PICTURE_NODES = new Set(
  ("BasicGuider BasicScheduler CFGGuider CheckpointLoaderSimple CLIPLoader CLIPSetLastLayer CLIPTextEncode CLIPTextEncodeFlux " +
    "CLIPTextEncodeSDXL CLIPTextEncodeSDXLRefiner ConditioningCombine ConditioningZeroOut ControlNetApplyAdvanced ControlNetLoader " +
    "DualCLIPLoader EmptyLatentImage EmptySD3LatentImage FluxGuidance ImageInvert ImageScale ImageScaleBy ImageUpscaleWithModel " +
    "KSampler KSamplerAdvanced KSamplerSelect LatentUpscale LatentUpscaleBy LoadImage LoadImageMask LoraLoader LoraLoaderModelOnly " +
    "ModelSamplingAuraFlow ModelSamplingFlux ModelSamplingSD3 PreviewImage RandomNoise SamplerCustom SamplerCustomAdvanced " +
    "SaveImage TripleCLIPLoader UNETLoader UpscaleModelLoader VAEDecode VAEDecodeTiled VAEEncode VAELoader").split(" "),
);

/** A file in ComfyUI's input folder itself: no folders, and no "[output]" or "[temp]" suffix. */
const PLAIN_IMAGE = /^(?!\.)[^/\\\[\]:]+$/;


/** Checks a workflow file ("Save (API Format)"), whoever wrote it. Returns a plain message or null. */
export function checkWorkflow(value: unknown, allowedNodes: string[] = []): string | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return "The workflow file is not a ComfyUI API workflow.";
  const nodes = Object.values(value as Record<string, unknown>);
  if (nodes.length === 0 || !nodes.every((n) => typeof n === "object" && n !== null && typeof (n as ApiNode).class_type === "string")) {
    return "The workflow file is not in ComfyUI API format (use Save (API Format)).";
  }
  if (!nodes.some((n) => (n as ApiNode).class_type === "SaveImage")) return "The workflow has no Save Image node, so no picture would be kept.";
  if (!nodes.some((n) => textInput(n as ApiNode) !== null)) return "The workflow has no text prompt node.";
  for (const node of nodes as ApiNode[]) {
    const type = node.class_type;
    if (!PICTURE_NODES.has(type) && !allowedNodes.includes(type)) {
      return `The workflow uses the node ${type.slice(0, 80)}, which Faraday does not run. If you trust it, choose the workflow again under Connect, Pictures, and allow it there.`;
    }
    const image = node.inputs?.image;
    if ((type === "LoadImage" || type === "LoadImageMask") && !(typeof image === "string" && PLAIN_IMAGE.test(image))) {
      return "The workflow loads an image file from outside ComfyUI's input folder.";
    }
  }
  return null;
}

/**
 * Looks up every node in ComfyUI's own list. Nodes that call an online service are never run. For a private chat only the
 * nodes that come with ComfyUI are run, because an added node can read, write or send anything.
 */
export function checkNodes(workflow: ApiWorkflow, objectInfo: Record<string, unknown>, privateChat: boolean): string | null {
  for (const { class_type: name } of Object.values(workflow)) {
    const info = objectInfo[name] as { api_node?: boolean; python_module?: string } | undefined;
    if (!info) return `ComfyUI does not have the node ${name.slice(0, 80)}.`;
    const from = info.python_module ?? "";
    if (info.api_node === true || from.startsWith("comfy_api_nodes")) return `The workflow uses ${name.slice(0, 80)}, which sends work to an online service. Faraday only makes pictures on this computer.`;
    if (privateChat && from !== "nodes" && !from.startsWith("comfy_extras.")) {
      return `This chat is private, and the workflow uses ${name.slice(0, 80)}, which does not come with ComfyUI. Use the default workflow.`;
    }
  }
  return null;
}

/** Keeps a private chat's picture out of ComfyUI's output folder: a preview is a temporary file with a random name. */
export function asPreview(workflow: ApiWorkflow): ApiWorkflow {
  const nodes = Object.entries(workflow).map(([id, node]): [string, ApiNode] =>
    node.class_type === "SaveImage" ? [id, { class_type: "PreviewImage", inputs: { images: node.inputs.images } }] : [id, node],
  );
  return Object.fromEntries(nodes);
}

/** Where a node takes the words of a picture, or null when it takes none. */
function textInput(node: ApiNode | undefined): "text" | "prompt" | null {
  if (node?.class_type === "CLIPTextEncode") return "text";
  return /^TextEncodeQwenImageEdit(Plus)?$/.test(node?.class_type ?? "") ? "prompt" : null;
}

/** Puts the new prompt into the text node that feeds the sampler's positive input, and gives it a new seed when it has one. */
export function applyPrompt(workflow: ApiWorkflow, prompt: string): ApiWorkflow {
  const copy: ApiWorkflow = structuredClone(workflow);
  const sampler = Object.values(copy).find((n) => n.class_type === "KSampler" || n.class_type === "KSamplerAdvanced");
  // Some layouts put other steps between the words and the sampler, so the link is followed back.
  let link = sampler?.inputs.positive;
  let linked: ApiNode | undefined;
  for (let hops = 0; hops < 8 && Array.isArray(link) && typeof link[0] === "string"; hops += 1) {
    linked = copy[link[0]];
    if (textInput(linked)) break;
    link = linked?.inputs.conditioning ?? linked?.inputs.positive;
  }
  const target = textInput(linked) ? linked : Object.values(copy).find((n) => textInput(n));
  const key = textInput(target);
  if (target && key) target.inputs[key] = prompt;
  // The saved name is Faraday's, so a workflow cannot choose where ComfyUI writes.
  for (const node of Object.values(copy)) if (node.class_type === "SaveImage") node.inputs.filename_prefix = "faraday";
  if (sampler && "seed" in sampler.inputs) sampler.inputs.seed = Math.floor(Math.random() * 2 ** 31);
  return copy;
}

/** Deletes ComfyUI's temporary copy of a picture, but only a file that holds exactly the bytes Faraday fetched. */
export function removeTempCopy(tempDir: string, subfolder: string, filename: string, bytes: Buffer): boolean {
  if (!/^[\w. -]+\.png$/.test(filename) || subfolder.split(/[/\\]/).includes("..") || isAbsolute(subfolder)) return false;
  const path = join(tempDir, subfolder, filename);
  try {
    if (!lstatSync(path).isFile() || !readFileSync(path).equals(bytes)) return false;
    unlinkSync(path);
    return true;
  } catch {
    return false;
  }
}

/** Workflow files the owner put in pictures/workflows. */
export function listWorkflowFiles(pictureDir: string): string[] {
  const folder = join(pictureDir, "workflows");
  if (!existsSync(folder)) return [];
  return readdirSync(folder)
    .filter((name) => name.endsWith(".json") && /^[A-Za-z0-9_.-]{1,80}$/.test(name))
    .map((name) => name.slice(0, -".json".length))
    .sort();
}

export function readWorkflowFile(pictureDir: string, name: string): unknown {
  return JSON.parse(readFileSync(join(pictureDir, "workflows", `${name}.json`), "utf8")) as unknown;
}
