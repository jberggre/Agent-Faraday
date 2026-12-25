// The baton folder: plain files Faraday leaves for the owner to pick up by hand.
// Faraday writes a brief and assets into <root>/<id>/, and reads whatever the owner
// saves into RESULT/. It never opens, types into or launches the target app. Only
// the file system is touched, through reads and writes of plain files.

import { randomBytes } from "node:crypto";
import { constants } from "node:fs";
import { lstat, mkdir, open, readdir, readFile, writeFile } from "node:fs/promises";
import { extname, join } from "node:path";

export type BatonStatus = "waiting" | "result_ready" | "done";

export interface BatonRecord {
  id: string;
  title: string;
  target: string;
  createdAt: number;
  status: BatonStatus;
}

export interface BatonInfo extends BatonRecord {
  path: string;
}

export interface BatonFile {
  name: string;
  size: number;
}

export interface BatonResult {
  files: BatonFile[];
  text: string;
}

export interface BatonAsset {
  name: string;
  data: Uint8Array | string;
}

export interface BatonInput {
  title: string;
  brief: string;
  assets?: BatonAsset[];
  target: string;
}

export interface BatonOptions {
  root: string;
  now?: () => number;
  idFn?: () => string;
}

export interface Baton {
  create(input: BatonInput): Promise<BatonInfo>;
  list(): Promise<BatonInfo[]>;
  readResult(id: string): Promise<BatonResult | null>;
  markDone(id: string): Promise<void>;
}

const MAX_LIST = 200;
const MAX_TEXT = 20 * 1024;
const MAX_NAME = 100;
const MAX_EXT = 20;
const RECORD_FILE = "baton.json";
const BRIEF_FILE = "BRIEF.md";
const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const STATUSES: readonly string[] = ["waiting", "result_ready", "done"];

function assertId(id: string): void {
  if (typeof id !== "string" || !ID_PATTERN.test(id) || id.includes("..")) {
    throw new Error(`invalid baton id: ${JSON.stringify(id)}`);
  }
}

function defaultId(): string {
  return `${Date.now().toString(36)}-${randomBytes(6).toString("hex")}`;
}

function sanitiseAssetName(raw: string): string {
  const cleaned = raw
    .replace(/[\\/]/g, "_")
    .replace(/\.\./g, "")
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .replace(/^\.+/, "")
    .trim();
  return cleaned === "" ? "asset" : cleaned;
}

function splitExt(name: string): { stem: string; ext: string } {
  const ext = extname(name);
  if (ext.length === 0 || ext.length > MAX_EXT) return { stem: name, ext: "" };
  return { stem: name.slice(0, -ext.length), ext };
}

function fitName(name: string, suffix: string): string {
  const { stem, ext } = splitExt(name);
  const room = MAX_NAME - ext.length - suffix.length;
  return `${stem.slice(0, Math.max(1, room))}${suffix}${ext}`;
}

function uniqueAssetName(raw: string, used: Set<string>): string {
  const base = sanitiseAssetName(raw);
  let candidate = fitName(base, "");
  for (let n = 2; used.has(candidate); n += 1) {
    candidate = fitName(base, `-${n}`);
  }
  used.add(candidate);
  return candidate;
}

function briefText(input: BatonInput, assetNames: string[]): string {
  const title = input.title.replace(/[\r\n]+/g, " ").trim();
  const lines = [
    `# ${title}`,
    "",
    `Target app: ${input.target}`,
    "",
    "Open this app yourself. Faraday does not open or type into it.",
    "",
    "## Brief",
    "",
    input.brief,
    "",
  ];
  if (assetNames.length > 0) {
    lines.push("## Assets", "", ...assetNames.map((name) => `- assets/${name}`), "");
  }
  lines.push(
    "## Checklist",
    "",
    "- [ ] When you are done: save your output into the RESULT folder next to this file",
    "",
  );
  return lines.join("\n");
}

function isBatonStatus(value: unknown): value is BatonStatus {
  return typeof value === "string" && STATUSES.includes(value);
}

function parseRecord(value: unknown): BatonRecord | null {
  if (typeof value !== "object" || value === null) return null;
  const raw = value as Record<string, unknown>;
  if (
    typeof raw.id !== "string" ||
    typeof raw.title !== "string" ||
    typeof raw.target !== "string" ||
    typeof raw.createdAt !== "number" ||
    !isBatonStatus(raw.status)
  ) {
    return null;
  }
  return { id: raw.id, title: raw.title, target: raw.target, createdAt: raw.createdAt, status: raw.status };
}

async function readRecord(dir: string): Promise<BatonRecord | null> {
  try {
    return parseRecord(JSON.parse(await readFile(join(dir, RECORD_FILE), "utf8")));
  } catch {
    return null;
  }
}

async function writeRecord(dir: string, record: BatonRecord): Promise<void> {
  await writeFile(join(dir, RECORD_FILE), `${JSON.stringify(record, null, 2)}\n`);
}

async function regularFiles(dir: string): Promise<BatonFile[]> {
  let names: string[];
  try {
    names = (await readdir(dir)).sort();
  } catch {
    return [];
  }
  const files: BatonFile[] = [];
  for (const name of names.slice(0, MAX_LIST)) {
    const info = await lstat(join(dir, name)).catch(() => null);
    if (info !== null && info.isFile()) files.push({ name, size: info.size });
  }
  return files;
}

async function readCapped(path: string, limit: number): Promise<Buffer> {
  const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const buffer = Buffer.alloc(limit);
    const { bytesRead } = await handle.read(buffer, 0, limit, 0);
    return buffer.subarray(0, bytesRead);
  } finally {
    await handle.close();
  }
}

async function collectText(resultDir: string, files: BatonFile[]): Promise<string> {
  let text = "";
  for (const file of files) {
    if (!/\.(md|txt)$/i.test(file.name)) continue;
    const label = `--- ${file.name} ---\n`;
    const room = MAX_TEXT - text.length - label.length - 1;
    if (room <= 0) break;
    const bytes = await readCapped(join(resultDir, file.name), room);
    if (bytes.includes(0)) continue;
    text += `${label}${bytes.toString("utf8")}\n`;
  }
  return text;
}

async function listBatons(root: string): Promise<BatonInfo[]> {
  let names: string[];
  try {
    names = await readdir(root);
  } catch {
    return [];
  }
  const infos: BatonInfo[] = [];
  for (const name of names) {
    if (!ID_PATTERN.test(name) || name.includes("..")) continue;
    const dir = join(root, name);
    const info = await lstat(dir).catch(() => null);
    if (info === null || !info.isDirectory()) continue;
    const record = await readRecord(dir);
    if (record === null || record.id !== name) continue;
    infos.push({ ...record, path: dir });
  }
  return infos.sort((a, b) => b.createdAt - a.createdAt);
}

export function createBaton(options: BatonOptions): Baton {
  const { root } = options;
  const now = options.now ?? (() => Date.now());
  const idFn = options.idFn ?? defaultId;

  return {
    async create(input: BatonInput): Promise<BatonInfo> {
      const id = idFn();
      assertId(id);
      await mkdir(root, { recursive: true });
      const dir = join(root, id);
      await mkdir(dir);
      await mkdir(join(dir, "assets"));
      await mkdir(join(dir, "RESULT"));

      const used = new Set<string>();
      const assetNames: string[] = [];
      for (const asset of input.assets ?? []) {
        const name = uniqueAssetName(asset.name, used);
        await writeFile(join(dir, "assets", name), asset.data);
        assetNames.push(name);
      }

      await writeFile(join(dir, BRIEF_FILE), briefText(input, assetNames));
      const record: BatonRecord = {
        id,
        title: input.title,
        target: input.target,
        createdAt: now(),
        status: "waiting",
      };
      await writeRecord(dir, record);
      return { ...record, path: dir };
    },

    async list(): Promise<BatonInfo[]> {
      return listBatons(root);
    },

    async readResult(id: string): Promise<BatonResult | null> {
      assertId(id);
      const dir = join(root, id);
      const record = await readRecord(dir);
      if (record === null) return null;
      const files = await regularFiles(join(dir, "RESULT"));
      if (files.length === 0) return null;
      if (record.status === "waiting") {
        await writeRecord(dir, { ...record, status: "result_ready" });
      }
      const text = await collectText(join(dir, "RESULT"), files);
      return { files, text };
    },

    async markDone(id: string): Promise<void> {
      assertId(id);
      const dir = join(root, id);
      const record = await readRecord(dir);
      if (record === null) throw new Error(`no baton with id ${id}`);
      await writeRecord(dir, { ...record, status: "done" });
    },
  };
}

export function watchBaton(root: string, onResult: (id: string) => void, intervalMs = 2000): () => void {
  const seen = new Set<string>();
  let busy = false;
  let stopped = false;

  async function scan(): Promise<void> {
    if (busy || stopped) return;
    busy = true;
    try {
      const batons = await listBatons(root);
      for (const baton of batons) {
        if (stopped) return;
        if (seen.has(baton.id)) continue;
        const files = await regularFiles(join(baton.path, "RESULT"));
        if (stopped) return;
        if (files.length > 0) {
          seen.add(baton.id);
          onResult(baton.id);
        }
      }
    } catch {
      // A missing or unreadable folder is retried on the next tick.
    } finally {
      busy = false;
    }
  }

  const timer = setInterval(() => {
    void scan();
  }, intervalMs);
  timer.unref();

  return () => {
    stopped = true;
    clearInterval(timer);
  };
}
