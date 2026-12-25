// What this computer can run: graphics and its memory, RAM and free disk.
// Every external read is injectable so tests never touch real hardware.

import { execFile } from "node:child_process";
import { readFile, readdir, statfs, stat } from "node:fs/promises";
import { homedir, totalmem } from "node:os";
import { dirname, join } from "node:path";
import type { SetupMachine, SetupGpu } from "@faraday/protocol";

const MIB = 1024 * 1024;
const CACHE_MS = 60_000;
/** Where the Ollama system service keeps models on Linux installs. Checked only when it exists. */
export const OLLAMA_SYSTEM_MODELS = "/usr/share/ollama/.ollama/models";

export interface MachineDeps {
  /** Runs nvidia-smi and returns its stdout, or throws when the tool is missing. */
  queryGpu?: () => Promise<string>;
  /** Where Linux lists graphics cards, and which system this is. */
  drmPath?: string;
  platform?: NodeJS.Platform;
  arch?: string;
  totalMemBytes?: () => number;
  /** Directory whose filesystem is measured for free space. */
  diskPath?: string;
  /** Ollama's system models folder. Its free space counts when it exists. */
  ollamaModelsPath?: string;
  now?: () => number;
  /** Test seams: free space at a path, and whether a path exists. */
  statfsFn?: (path: string) => Promise<{ bavail: number | bigint; bsize: number | bigint }>;
  existsFn?: (path: string) => Promise<boolean>;
}

/** Free megabytes on the filesystem holding `path`. A folder that cannot be measured uses its nearest parent that can. */
async function freeMbAt(path: string, statfsFn: NonNullable<MachineDeps["statfsFn"]>): Promise<number> {
  let current = path;
  for (;;) {
    try {
      const stats = await statfsFn(current);
      return Math.floor((Number(stats.bavail) * Number(stats.bsize)) / MIB);
    } catch {
      const parent = dirname(current);
      if (parent === current) return 0;
      current = parent;
    }
  }
}

/** A folder that exists but cannot be read still counts: Ollama uses it even when this user cannot list it. */
async function defaultExists(path: string): Promise<boolean> {
  try {
    await stat(path);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EACCES";
  }
}

const NVIDIA_ARGS = ["--query-gpu=name,memory.total", "--format=csv,noheader,nounits"];

/** Parses `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits`. Picks the GPU with the most VRAM. */
export function parseNvidiaSmi(output: string): SetupGpu | null {
  let best: SetupGpu | null = null;
  for (const line of output.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const comma = trimmed.lastIndexOf(",");
    if (comma <= 0) continue;
    const name = trimmed.slice(0, comma).trim();
    const vram = Number(trimmed.slice(comma + 1).trim());
    if (!name || !Number.isFinite(vram) || vram <= 0) continue;
    if (!best || vram > best.vramMb) best = { name, vendor: "nvidia", vramMb: Math.round(vram) };
  }
  return best;
}

function runNvidiaSmi(): Promise<string> {
  return new Promise((resolvePromise, reject) => {
    execFile("nvidia-smi", NVIDIA_ARGS, { timeout: 3000 }, (error, stdout) => {
      if (error) reject(error);
      else resolvePromise(stdout);
    });
  });
}

/** An AMD chip built into the processor sets aside only a little memory. Below this, estimates leave it out. */
const MIN_AMD_CARD_MB = 4 * 1024;
const VENDORS: Record<string, "nvidia" | "amd" | "intel"> = { "0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel" };

/** Reads the cards Linux lists in /sys/class/drm. Used only when nvidia-smi gave nothing. */
async function readLinuxGraphics(drmPath: string): Promise<Pick<SetupMachine, "gpu" | "otherGraphics">> {
  const text = (path: string) => readFile(path, "utf8").then((value) => value.trim(), () => "");
  const seen = new Set<"nvidia" | "amd" | "intel">();
  let amdMb = 0;
  for (const entry of await readdir(drmPath).catch(() => [] as string[])) {
    if (!/^card\d+$/.test(entry)) continue;
    const vendor = VENDORS[await text(join(drmPath, entry, "device", "vendor"))];
    if (!vendor) continue;
    seen.add(vendor);
    if (vendor !== "amd") continue;
    const bytes = Number(await text(join(drmPath, entry, "device", "mem_info_vram_total")));
    if (Number.isFinite(bytes)) amdMb = Math.max(amdMb, Math.round(bytes / MIB));
  }
  if (amdMb >= MIN_AMD_CARD_MB) return { gpu: { name: "AMD graphics card", vendor: "amd", vramMb: amdMb } };
  const other = (["nvidia", "amd", "intel"] as const).find((vendor) => seen.has(vendor));
  return { gpu: null, ...(other ? { otherGraphics: other } : {}) };
}

export async function readMachine(deps: MachineDeps = {}): Promise<SetupMachine> {
  const now = deps.now ?? (() => Date.now());
  let gpu: SetupGpu | null = null;
  try {
    gpu = parseNvidiaSmi(await (deps.queryGpu ?? runNvidiaSmi)());
  } catch {
    gpu = null;
  }
  let graphics: Pick<SetupMachine, "gpu" | "otherGraphics"> = { gpu };
  const platform = deps.platform ?? process.platform;
  if (!gpu && platform === "linux") graphics = await readLinuxGraphics(deps.drmPath ?? "/sys/class/drm");
  if (!gpu && platform === "darwin" && (deps.arch ?? process.arch) === "arm64") graphics = { gpu: null, otherGraphics: "apple" };
  const ramBytes = (deps.totalMemBytes ?? totalmem)();
  const diskPath = deps.diskPath ?? process.env.OLLAMA_MODELS ?? homedir();
  const statfsFn = deps.statfsFn ?? ((path: string) => statfs(path));
  // Downloads go to Ollama's models folder, which may be on another disk. The smaller free value is the safe one.
  const frees = [await freeMbAt(diskPath, statfsFn)];
  const ollamaPath = deps.ollamaModelsPath ?? OLLAMA_SYSTEM_MODELS;
  if (await (deps.existsFn ?? defaultExists)(ollamaPath)) frees.push(await freeMbAt(ollamaPath, statfsFn));
  const freeDiskMb = Math.min(...frees);
  return { ...graphics, ramMb: Math.round(ramBytes / MIB), freeDiskMb, checkedAt: now() };
}

/** Wraps readMachine with a short cache so polling GET /api/setup does not run nvidia-smi every time. */
export function createMachineProbe(deps: MachineDeps = {}): (options?: { fresh?: boolean }) => Promise<SetupMachine> {
  const now = deps.now ?? (() => Date.now());
  let cached: { at: number; value: SetupMachine } | null = null;
  return async (options = {}) => {
    if (!options.fresh && cached && now() - cached.at < CACHE_MS) return cached.value;
    const value = await readMachine(deps);
    cached = { at: now(), value };
    return value;
  };
}
